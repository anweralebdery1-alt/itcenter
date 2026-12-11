"""خدمة «المتجهات» المشتركة — تحمل نموذج البحث بالمعنى مرة واحدة لكل الموقع.

كانت كل عملية من عمليات الموقع (gunicorn) تحمّل نسختها من النموذج (~460 م.ب لكل عملية).
هذه الخدمة الصغيرة تحمله مرة واحدة وتجيب عبر مقبس يونكس محلي، فتبقى عمليات الموقع خفيفة.

البروتوكول: سطر JSON {"texts": ["query: ...", ...]} ← سطر JSON {"vectors": "<base64 float32>", "dim": 384}
التشغيل (systemd): python store/embed_server.py   مع PILOT_SEARCH_MODEL و PILOT_EMBED_SOCKET
لا يعتمد على Django.
"""
import base64
import json
import os
import socketserver
import sys
import threading
from pathlib import Path

MAX_TEXTS = 64
MAX_LINE = 1_000_000


def load(folder):
    import onnxruntime as ort
    from tokenizers import Tokenizer
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 1
    opts.inter_op_num_threads = 1
    opts.enable_cpu_mem_arena = False          # ذاكرة أقل بعد كل طلب
    opts.log_severity_level = 3
    tokenizer = Tokenizer.from_file(str(Path(folder) / 'tokenizer.json'))
    tokenizer.enable_padding()
    tokenizer.enable_truncation(max_length=128)
    session = ort.InferenceSession(str(Path(folder) / 'model.onnx'), sess_options=opts,
                                   providers=['CPUExecutionProvider'])
    return tokenizer, session


def make_encoder(folder):
    import numpy as np
    tokenizer, session = load(folder)
    names = [i.name for i in session.get_inputs()]
    lock = threading.Lock()

    def encode(texts):
        batch = tokenizer.encode_batch(texts)
        arrays = {
            'input_ids': np.array([x.ids for x in batch], dtype=np.int64),
            'attention_mask': np.array([x.attention_mask for x in batch], dtype=np.int64),
            'token_type_ids': np.array([x.type_ids for x in batch], dtype=np.int64),
        }
        with lock:
            hidden = session.run(None, {n: arrays[n] for n in names})[0]
        mask = arrays['attention_mask'][..., None]
        vectors = (hidden * mask).sum(axis=1) / mask.sum(axis=1).clip(min=1)
        norms = np.linalg.norm(vectors, axis=1, keepdims=True).clip(min=1e-12)
        return (vectors / norms).astype('float32')
    return encode


def serve(socket_path, folder):
    encode = make_encoder(folder)

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            self.request.settimeout(5)
            try:
                line = self.rfile.readline(MAX_LINE)
                texts = json.loads(line.decode('utf-8')).get('texts') or []
                if not isinstance(texts, list) or not texts or len(texts) > MAX_TEXTS:
                    raise ValueError('texts')
                vectors = encode([str(t)[:2000] for t in texts])
                out = {'vectors': base64.b64encode(vectors.tobytes()).decode('ascii'), 'dim': int(vectors.shape[1])}
            except Exception as exc:                       # نرد بالخطأ ولا نسقط الخدمة
                out = {'error': str(exc)[:200]}
            self.wfile.write(json.dumps(out).encode('utf-8') + b'\n')

    class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
        daemon_threads = True

    path = Path(socket_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    with Server(str(path), Handler) as server:
        os.chmod(str(path), 0o660)
        print(f'embed server ready on {path}', flush=True)
        server.serve_forever()


if __name__ == '__main__':
    serve(os.environ.get('PILOT_EMBED_SOCKET', '/run/itcenter-ai/embed.sock'),
          os.environ.get('PILOT_SEARCH_MODEL') or sys.exit('PILOT_SEARCH_MODEL is required'))
