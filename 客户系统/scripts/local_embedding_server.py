"""轻量本地 embedding 服务：为 Dify Ollama 供应商提供兼容的 /api/embed 接口。

运行环境：已安装 fastembed 的 Python 3.13 环境（服务器部署时可复用 Dify API 镜像）。
模型与缓存目录通过环境变量配置；默认使用 BAAI/bge-small-zh-v1.5（512 维中文模型）。
"""
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODEL_NAME = os.environ.get('EMBED_MODEL', 'BAAI/bge-small-zh-v1.5')
CACHE_DIR = os.environ.get('EMBED_CACHE_DIR', '/opt/embed-service/models')
HOST = os.environ.get('EMBED_HOST', '0.0.0.0')
PORT = int(os.environ.get('EMBED_PORT', '11434'))

_model = None
_model_lock = threading.Lock()


def get_model():
    global _model
    if _model is None:
        with _model_lock:
            if _model is None:
                from fastembed import TextEmbedding

                started = time.time()
                _model = TextEmbedding(model_name=MODEL_NAME, cache_dir=CACHE_DIR)
                print(
                    f'local embedding model loaded: {MODEL_NAME} in {time.time() - started:.1f}s',
                    flush=True,
                )
    return _model


class Handler(BaseHTTPRequestHandler):
    server_version = 'LocalEmbedding/1.0'

    def log_message(self, fmt, *args):
        # Keep request logs small and free of document content.
        print('%s %s' % (self.address_string(), fmt % args), flush=True)

    def _send(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path in ('/', '/health'):
            return self._send(200, {'status': 'ok', 'model': MODEL_NAME})
        if self.path == '/api/tags':
            return self._send(200, {
                'models': [{
                    'name': MODEL_NAME,
                    'model': MODEL_NAME,
                    'size': 0,
                    'modified_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                }]
            })
        return self._send(404, {'error': 'not found'})

    def do_POST(self):
        if self.path not in ('/api/embed', '/api/embeddings'):
            return self._send(404, {'error': 'not found'})
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if length <= 0 or length > 20 * 1024 * 1024:
                raise ValueError('请求体大小不合法')
            payload = json.loads(self.rfile.read(length).decode('utf-8'))
            if self.path == '/api/embeddings':
                texts = [str(payload.get('prompt') or '')]
            else:
                raw_inputs = payload.get('input')
                texts = [str(item) for item in raw_inputs] if isinstance(raw_inputs, list) else [str(raw_inputs or '')]
            if not texts:
                return self._send(400, {'error': 'input must not be empty'})
            if len(texts) > 256:
                return self._send(400, {'error': 'too many inputs in one request'})
            vectors = [
                vector.tolist() if hasattr(vector, 'tolist') else list(vector)
                for vector in get_model().embed(texts)
            ]
            if self.path == '/api/embeddings':
                return self._send(200, {'embedding': vectors[0]})
            return self._send(200, {'model': payload.get('model') or MODEL_NAME, 'embeddings': vectors})
        except Exception as error:
            print(f'embedding request failed: {type(error).__name__}: {error}', flush=True)
            return self._send(500, {'error': str(error)[:1000]})


def main():
    print(f'starting local embedding server on {HOST}:{PORT}, model={MODEL_NAME}', flush=True)
    get_model()
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == '__main__':
    main()
