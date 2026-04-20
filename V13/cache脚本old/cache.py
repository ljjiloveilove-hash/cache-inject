import datetime
import json
import os
import time
import uuid
import threading
import sys

import requests
from flask import Flask, Response, request

app = Flask(__name__)

UPSTREAM = "https://pro.gemai.cc"

DEFAULT_MAX_TOKENS = 32768


def log(msg):
    now = datetime.datetime.now().strftime("%H:%M:%S")
    print(f"[{now}] {msg}", flush=True)


# ═══════════════════════════════════════════════════════════════════
#  缓存自动刷新器（带倒计时显示）
# ═══════════════════════════════════════════════════════════════════

class CacheRefresher:
    def __init__(self, interval=240):
        self.interval = interval
        self.last_request = None
        self.last_request_time = None
        self.lock = threading.Lock()
        self.running = True
        self.last_update = time.time()
        self._line_count = 0
        
        thread = threading.Thread(target=self._run, daemon=True)
        thread.start()
        log("🔄 缓存刷新器已启动（每4分钟自动续命）")
    
    def update(self, json_data, headers):
        with self.lock:
            self.last_request = {
                "json": json_data,
                "headers": headers,
                "timestamp": time.time()
            }
            self.last_request_time = time.time()
            self.last_update = time.time()
        self._print_countdown()
    
    def _print_countdown(self):
        if not self.last_request_time:
            return
        
        elapsed = time.time() - self.last_request_time
        remaining = max(0, self.interval - elapsed)
        mins = int(remaining // 60)
        secs = int(remaining % 60)
        
        if self._line_count > 0:
            sys.stdout.write("\033[{0}A".format(self._line_count))
            sys.stdout.write("\033[2K")
            sys.stdout.flush()
        
        now = datetime.datetime.now().strftime("%H:%M:%S")
        countdown_str = f"\r[{now}] ⏱️ 缓存倒计时: {mins:02d}:{secs:02d}"
        print(countdown_str, flush=True)
        
        self._line_count = 1
    
    def _run(self):
        while self.running:
            time.sleep(1)
            
            with self.lock:
                has_request = self.last_request is not None
            
            if has_request:
                self._print_countdown()
            
            with self.lock:
                if not self.last_request:
                    continue
                
                elapsed = time.time() - self.last_request_time
                if elapsed < self.interval:
                    continue
                
                req = self.last_request.copy()
            
            req["json"]["model"] = "claude-haiku-4-5-20251001"
            req["json"]["max_tokens"] = 1
            
            messages = req["json"].get("messages", [])
            for msg in reversed(messages):
                if msg.get("role") == "user":
                    content = msg.get("content", "")
                    if isinstance(content, str):
                        msg["content"] = [{"type": "text", "text": ".", "cache_control": {"type": "ephemeral"}}]
                    elif isinstance(content, list):
                        for block in content:
                            if block.get("type") == "text":
                                block["text"] = "."
                                block["cache_control"] = {"type": "ephemeral"}
                                break
                    break
            
            try:
                sess = requests.Session()
                sess.trust_env = False
                
                resp = sess.post(
                    f"{UPSTREAM}/v1/messages",
                    headers=req["headers"],
                    json=req["json"],
                    timeout=30,
                    proxies={"http": None, "https": None}
                )
                
                with self.lock:
                    self.last_request_time = time.time()
                
                now = datetime.datetime.now().strftime("%H:%M:%S")
                if resp.status_code == 200:
                    print(f"[{now}] ✅ 缓存已续命！倒计时已重置", flush=True)
                else:
                    print(f"[{now}] ⚠️ 缓存续命失败 status={resp.status_code}", flush=True)
                    
            except Exception as e:
                now = datetime.datetime.now().strftime("%H:%M:%S")
                print(f"[{now}] ⚠️ 缓存续命出错: {str(e)[:50]}", flush=True)


refresher = CacheRefresher(interval=240)


# ═══════════════════════════════════════════════════════════════════
#  后续代码保持不变
# ═══════════════════════════════════════════════════════════════════

def inject_cache_to_content(content):
    if isinstance(content, str):
        return [{"type": "text", "text": content, "cache_control": {"type": "ephemeral"}}]
    elif isinstance(content, list):
        for block in content:
            if block.get("type") == "text":
                block["cache_control"] = {"type": "ephemeral"}
                return True
        content.append({"type": "text", "text": "", "cache_control": {"type": "ephemeral"}})
        return True
    return False


def inject_cache_control_anthropic(data):
    messages = data.get("messages", [])
    last_user_idx = -1
    for i in range(len(messages) - 1, -1, -1):
        if messages[i].get("role") == "user":
            last_user_idx = i
            break
    
    if last_user_idx >= 0:
        msg = messages[last_user_idx]
        content = msg.get("content", "")
        if inject_cache_to_content(content):
            msg["content"] = content if isinstance(content, list) else [
                {"type": "text", "text": content, "cache_control": {"type": "ephemeral"}}
            ]
            log(f"✅ 注入 cache_control 到 messages[{last_user_idx}]")


def convert_openai_to_anthropic(data):
    model = data.get("model", "claude-sonnet-4-20250514")
    stream = data.get("stream", False)
    messages = data.get("messages", [])
    
    system_content = ""
    converted_messages = []
    
    for msg in messages:
        role = msg.get("role", "user")
        content = msg.get("content", "")
        
        if role == "system":
            if isinstance(content, list):
                system_content = "\n".join(b.get("text", "") for b in content if b.get("type") == "text")
            else:
                system_content = str(content)
        elif role in ("user", "assistant"):
            converted_messages.append({"role": role, "content": content})
        elif role == "tool":
            tool_content = content if isinstance(content, str) else json.dumps(content)
            converted_messages.append({"role": "user", "content": f"[tool result]: {tool_content}"})
    
    anthropic_data = {
        "model": model,
        "stream": stream,
        "max_tokens": data.get("max_tokens", DEFAULT_MAX_TOKENS),
    }
    
    if system_content:
        anthropic_data["system"] = system_content
    
    anthropic_data["messages"] = converted_messages
    
    last_user_idx = -1
    for i in range(len(converted_messages) - 1, -1, -1):
        if converted_messages[i].get("role") == "user":
            last_user_idx = i
            break
    
    if last_user_idx >= 0:
        msg = converted_messages[last_user_idx]
        content = msg.get("content", "")
        new_content = inject_cache_to_content(content)
        if new_content:
            msg["content"] = new_content
            log(f"✅ 注入 cache_control 到最后一条 user message (index={last_user_idx})")
    
    for param in ("temperature", "top_p", "stop_sequences", "metadata", "thinking"):
        if param in data:
            anthropic_data[param] = data[param]
    
    return anthropic_data


def inject_cache_control_openai_native(data):
    messages = data.get("messages", [])
    last_user_idx = -1
    for i in range(len(messages) - 1, -1, -1):
        if messages[i].get("role") == "user":
            last_user_idx = i
            break
    
    if last_user_idx >= 0:
        msg = messages[last_user_idx]
        content = msg.get("content", "")
        new_content = inject_cache_to_content(content)
        if new_content:
            msg["content"] = new_content
            log(f"✅ OpenAI 原生: 注入 cache_control 到 messages[{last_user_idx}]")
            return True
    
    return False


class AnthropicStreamConverter:
    def __init__(self):
        self.msg_id = None
        self.model = "claude"
    
    def make_chunk(self, delta=None, finish_reason=None):
        delta = delta or {}
        choice = {"index": 0, "delta": delta}
        if finish_reason:
            choice["finish_reason"] = finish_reason
        
        body = {
            "id": self.msg_id or f"chatcmpl-{uuid.uuid4().hex[:8]}",
            "object": "chat.completion.chunk",
            "created": int(datetime.datetime.now().timestamp()),
            "model": self.model,
            "choices": [choice]
        }
        return b"data: " + json.dumps(body, ensure_ascii=False).encode("utf-8") + b"\n\n"
    
    def parse_and_convert(self, raw_bytes):
        text = raw_bytes.decode("utf-8", errors="replace")
        segments = text.split("\n\n")
        
        for seg in segments:
            seg = seg.strip()
            if not seg:
                continue
            
            lines = seg.split("\n")
            data_str = ""
            
            for line in lines:
                line = line.rstrip("\r")
                if line.startswith("data:"):
                    data_str = line[5:].strip()
            
            if data_str == "[DONE]":
                yield b"data: [DONE]\n\n"
                continue
            
            if not data_str:
                continue
            
            try:
                data = json.loads(data_str)
            except json.JSONDecodeError:
                continue
            
            chunk_type = data.get("type", "")
            
            if chunk_type == "message_start":
                msg = data.get("message", {})
                self.msg_id = msg.get("id", f"chatcmpl-{uuid.uuid4().hex[:8]}")
                self.model = msg.get("model", data.get("model", "claude"))
                yield self.make_chunk({"role": "assistant", "content": ""})
            
            elif chunk_type == "content_block_delta":
                delta = data.get("delta", {})
                delta_type = delta.get("type", "")
                
                if delta_type == "text_delta":
                    text_content = delta.get("text", "")
                    if text_content:
                        yield self.make_chunk({"content": text_content})
            
            elif chunk_type == "message_delta":
                delta = data.get("delta", {})
                stop_reason = delta.get("stop_reason", "end_turn")
                yield self.make_chunk({}, finish_reason=stop_reason)
            
            elif chunk_type == "message_stop":
                yield b"data: [DONE]\n\n"


class OpenAIStreamConverter:
    def __init__(self):
        self.msg_id = None
        self.model = "gpt"
    
    def convert_chunk(self, chunk_data):
        if chunk_data.get("object") == "chat.completion.chunk":
            return b"data: " + json.dumps(chunk_data, ensure_ascii=False).encode("utf-8") + b"\n\n"
        elif chunk_data.get("object") == "chat.completion":
            body = {
                "id": chunk_data.get("id", f"chatcmpl-{uuid.uuid4().hex[:8]}"),
                "object": "chat.completion.chunk",
                "created": chunk_data.get("created", int(datetime.datetime.now().timestamp())),
                "model": chunk_data.get("model", "gpt"),
                "choices": [{
                    "index": 0,
                    "delta": chunk_data.get("choices", [{}])[0].get("message", {}),
                    "finish_reason": chunk_data.get("choices", [{}])[0].get("finish_reason")
                }]
            }
            return b"data: " + json.dumps(body, ensure_ascii=False).encode("utf-8") + b"\n\n" + b"data: [DONE]\n\n"
        return b""
    
    def parse_sse(self, raw_bytes):
        text = raw_bytes.decode("utf-8", errors="replace")
        
        for line in text.split("\n"):
            line = line.strip()
            if line.startswith("data:"):
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    yield b"data: [DONE]\n\n"
                    continue
                try:
                    data = json.loads(data_str)
                    yield self.convert_chunk(data)
                except json.JSONDecodeError:
                    continue


def build_anthropic_headers(incoming_headers):
    existing_beta = incoming_headers.get("anthropic-beta", "")
    
    if "prompt-caching" in existing_beta:
        beta_value = existing_beta
    else:
        beta_value = (existing_beta + ",prompt-caching-2024-07-31").strip(",")
    
    headers = {
        "Content-Type": "application/json",
        "Authorization": incoming_headers.get("Authorization", ""),
        "anthropic-version": incoming_headers.get("anthropic-version", "2023-06-01"),
        "anthropic-beta": beta_value,
    }
    
    skip = {"host", "content-length", "content-type", "authorization", "anthropic-beta"}
    for k, v in incoming_headers:
        if k.lower() not in skip:
            headers[k] = v
    
    return headers


def build_openai_headers(incoming_headers):
    headers = {
        "Content-Type": "application/json",
        "Authorization": incoming_headers.get("Authorization", ""),
    }
    
    skip = {"host", "content-length", "content-type", "authorization"}
    for k, v in incoming_headers:
        if k.lower() not in skip:
            headers[k] = v
    
    return headers


def make_json_response(upstream_resp):
    try:
        body = upstream_resp.json()
        usage = body.get("usage", {})
        log(f"📊 cache_read={usage.get('cache_read_input_tokens','N/A')}  "
            f"cache_write={usage.get('cache_creation_input_tokens','N/A')}  "
            f"input={usage.get('input_tokens','?')}  output={usage.get('output_tokens','?')}")
        r = Response(json.dumps(body), status=upstream_resp.status_code, content_type="application/json")
    except Exception:
        r = Response(upstream_resp.content, status=upstream_resp.status_code,
                     content_type=upstream_resp.headers.get("Content-Type", "application/json"))
    r.headers["Access-Control-Allow-Origin"] = "*"
    r.headers["Access-Control-Allow-Headers"] = "*"
    return r


def make_stream_response(generator_func):
    r = Response(generator_func(), status=200, content_type="text/event-stream")
    r.headers["X-Accel-Buffering"] = "no"
    r.headers["Cache-Control"] = "no-cache"
    r.headers["Access-Control-Allow-Origin"] = "*"
    r.headers["Access-Control-Allow-Headers"] = "*"
    return r


ANTHROPIC_MODELS = {
    "claude", "claude-opus", "claude-sonnet", "claude-haiku",
    "claude-3", "claude-3.5", "claude-4", "claude-5",
    "claude-opus-4", "claude-sonnet-4",
}

OPENAI_MODELS = {
    "gpt-4", "gpt-4-turbo", "gpt-4o", "gpt-4o-mini",
    "gpt-3.5-turbo", "o1", "o1-mini", "o1-preview", "o3", "o3-mini",
}


def detect_model_type(model_name):
    model_lower = model_name.lower()
    
    for prefix in ANTHROPIC_MODELS:
        if model_lower.startswith(prefix) or prefix in model_lower:
            return "anthropic"
    
    for prefix in OPENAI_MODELS:
        if model_lower.startswith(prefix) or prefix in model_lower:
            return "openai"
    
    return "openai"


for proxy_var in ["http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "all_proxy"]:
    os.environ.pop(proxy_var, None)

session = requests.Session()
session.trust_env = False

SSL_VERIFY = True


def make_request(method, url, headers=None, json=None, stream=False, timeout=120, retries=3):
    for attempt in range(retries):
        try:
            resp = session.request(
                method=method,
                url=url,
                headers=headers,
                json=json,
                stream=stream,
                timeout=timeout,
                proxies={"http": None, "https": None},
                verify=SSL_VERIFY,
            )
            return resp
        except requests.exceptions.ConnectionError as e:
            log(f"⚠️ 连接错误 (尝试 {attempt + 1}/{retries}): {str(e)[:100]}")
            if attempt < retries - 1:
                time.sleep(1)
            else:
                raise
        except requests.exceptions.Timeout as e:
            log(f"⚠️ 超时错误 (尝试 {attempt + 1}/{retries})")
            if attempt < retries - 1:
                time.sleep(1)
            else:
                raise


@app.route("/v1/messages", methods=["POST"])
def proxy_messages():
    data = request.get_json(force=True)
    log(f"🔵 [Anthropic] model={data.get('model','?')} stream={data.get('stream',False)}")
    
    inject_cache_control_anthropic(data)
    headers = build_anthropic_headers(request.headers)
    refresher.update(data, headers)
    
    try:
        resp = make_request(
            "POST",
            f"{UPSTREAM}/v1/messages",
            headers=headers, json=data,
            stream=data.get("stream", False), timeout=120
        )
        log(f"🟢 上游响应 status={resp.status_code}")
    except Exception as e:
        log(f"❌ 请求失败: {str(e)}")
        return Response(
            json.dumps({"error": {"type": "api_error", "message": str(e)}}),
            status=502, content_type="application/json"
        )
    
    if data.get("stream", False):
        converter = AnthropicStreamConverter()
        
        def generate():
            try:
                for raw in resp.iter_content(chunk_size=None):
                    for chunk in converter.parse_and_convert(raw):
                        yield chunk
            finally:
                log("✅ 流式响应结束")
        
        return make_stream_response(generate)
    else:
        return make_json_response(resp)


@app.route("/v1/chat/completions", methods=["POST"])
def proxy_chat_completions():
    data = request.get_json(force=True)
    model = data.get("model", "")
    stream = data.get("stream", False)
    model_type = detect_model_type(model)
    
    log(f"🔵 [OpenAI] model={model} type={model_type} stream={stream}")
    
    if model_type == "anthropic":
        log(f"🔄 路由到 Anthropic 端点")
        
        anthropic_data = convert_openai_to_anthropic(data)
        headers = build_anthropic_headers(request.headers)
        refresher.update(anthropic_data, headers)
        
        try:
            resp = make_request(
                "POST",
                f"{UPSTREAM}/v1/messages",
                headers=headers, json=anthropic_data,
                stream=stream, timeout=120
            )
            log(f"🟢 Anthropic 上游响应 status={resp.status_code}")
        except Exception as e:
            log(f"❌ 请求失败: {str(e)}")
            return Response(
                json.dumps({"error": {"type": "api_error", "message": str(e)}}),
                status=502, content_type="application/json"
            )
        
        if stream:
            converter = AnthropicStreamConverter()
            
            def generate():
                try:
                    for raw in resp.iter_content(chunk_size=None):
                        for chunk in converter.parse_and_convert(raw):
                            yield chunk
                finally:
                    log("✅ 流式响应结束")
            
            return make_stream_response(generate)
        else:
            return make_json_response(resp)
    
    else:
        log(f"🔄 路由到 OpenAI 端点")
        
        inject_cache_control_openai_native(data)
        headers = build_openai_headers(request.headers)
        
        try:
            resp = make_request(
                "POST",
                f"{UPSTREAM}/v1/chat/completions",
                headers=headers, json=data,
                stream=stream, timeout=120
            )
            log(f"🟢 OpenAI 上游响应 status={resp.status_code}")
        except Exception as e:
            log(f"❌ 请求失败: {str(e)}")
            return Response(
                json.dumps({"error": {"type": "api_error", "message": str(e)}}),
                status=502, content_type="application/json"
            )
        
        if stream:
            converter = OpenAIStreamConverter()
            
            def generate():
                try:
                    for raw in resp.iter_content(chunk_size=None):
                        for chunk in converter.parse_sse(raw):
                            yield chunk
                finally:
                    log("✅ 流式响应结束")
            
            return make_stream_response(generate)
        else:
            return make_json_response(resp)


@app.route("/v1/embeddings", methods=["POST"])
def proxy_embeddings():
    data = request.get_json(force=True)
    log(f"🔵 [Embeddings] model={data.get('model','?')}")
    
    headers = build_openai_headers(request.headers)
    try:
        resp = make_request("POST", f"{UPSTREAM}/v1/embeddings", headers=headers, json=data, timeout=60)
        log(f"🟢 上游响应 status={resp.status_code}")
        return make_json_response(resp)
    except Exception as e:
        log(f"❌ 请求失败: {str(e)}")
        return Response(
            json.dumps({"error": {"type": "api_error", "message": str(e)}}),
            status=502, content_type="application/json"
        )


@app.route("/<path:path>", methods=["GET", "POST", "OPTIONS", "DELETE", "PUT"])
def proxy_other(path):
    url = f"{UPSTREAM}/{path}"
    headers = dict(request.headers)
    headers.pop("Host", None)
    
    if request.method == "OPTIONS":
        r = Response("", status=200)
    else:
        try:
            resp = make_request(
                method=request.method, url=url,
                headers=headers, json=request.get_json(silent=True),
                timeout=60
            )
            r = Response(resp.content, status=resp.status_code,
                         content_type=resp.headers.get("Content-Type", "application/json"))
        except Exception as e:
            log(f"❌ 请求失败: {str(e)}")
            r = Response(
                json.dumps({"error": {"type": "api_error", "message": str(e)}}),
                status=502, content_type="application/json"
            )
    
    r.headers["Access-Control-Allow-Origin"] = "*"
    r.headers["Access-Control-Allow-Headers"] = "*"
    r.headers["Access-Control-Allow-Methods"] = "*"
    return r


if __name__ == "__main__":
    print("=" * 60, flush=True)
    print("  🤖 智能缓存代理 v8 (缓存历史 + 自动续命 + 倒计时)", flush=True)
    print("  • 缓存最后一条 user message", flush=True)
    print("  • 每4分钟自动续命缓存 (Haiku刷新)", flush=True)
    print("  • 实时显示缓存倒计时", flush=True)
    print(f"  • max_tokens 默认 {DEFAULT_MAX_TOKENS}", flush=True)
    print("  HTTP 地址: http://localhost:8080", flush=True)
    print("=" * 60, flush=True)
    app.run(host="0.0.0.0", port=8080, debug=False, threaded=True)