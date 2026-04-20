# ═══════════════════════════════════════════════════════════════════
#  修复：禁用系统代理
# ═══════════════════════════════════════════════════════════════════

import datetime
import json
import os
import uuid

import requests
from flask import Flask, Response, request

app = Flask(__name__)

UPSTREAM = "https://pro.gemai.cc"

# 清除代理环境变量
for proxy_var in ["http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "all_proxy"]:
    os.environ.pop(proxy_var, None)

session = requests.Session()
session.trust_env = False

SSL_VERIFY = True


def log(msg):
    now = datetime.datetime.now().strftime("%H:%M:%S")
    print(f"[{now}] {msg}", flush=True)


# ═══════════════════════════════════════════════════════════════════
#  Anthropic 格式缓存注入
# ═══════════════════════════════════════════════════════════════════

def inject_cache_control_anthropic(data):
    """为 Anthropic 格式注入 cache_control"""
    if "system" not in data:
        messages = data.get("messages", [])
        if messages and messages[0].get("role") == "user":
            content = messages[0].get("content", "")
            if isinstance(content, list):
                for block in content:
                    if block.get("type") == "text":
                        block["cache_control"] = {"type": "ephemeral"}
                        log("✅ 注入第一条 user message cache_control")
                        return
            elif isinstance(content, str):
                messages[0]["content"] = [
                    {"type": "text", "text": content, "cache_control": {"type": "ephemeral"}}
                ]
                log("✅ 注入第一条 user message cache_control (str)")
                return
        return
    
    sys_field = data["system"]
    if isinstance(sys_field, str):
        data["system"] = [
            {"type": "text", "text": sys_field, "cache_control": {"type": "ephemeral"}}
        ]
        log("✅ 注入 system cache_control (str)")
    elif isinstance(sys_field, list):
        for block in reversed(sys_field):
            if block.get("type") == "text":
                block["cache_control"] = {"type": "ephemeral"}
                log("✅ 注入 system cache_control (list)")
                break


# ═══════════════════════════════════════════════════════════════════
#  OpenAI → Anthropic 转换
# ═══════════════════════════════════════════════════════════════════

def convert_openai_to_anthropic(data):
    """将 OpenAI 格式转换为 Anthropic 格式"""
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
                system_content = "\n".join(
                    b.get("text", "") for b in content if b.get("type") == "text"
                )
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
        "max_tokens": data.get("max_tokens", 4096),
    }
    
    if system_content:
        anthropic_data["system"] = [
            {"type": "text", "text": system_content, "cache_control": {"type": "ephemeral"}}
        ]
        log("✅ 提取 system → 注入 cache_control")
    else:
        if converted_messages and converted_messages[0]["role"] == "user":
            first = converted_messages[0]
            fc = first.get("content", "")
            if isinstance(fc, str):
                first["content"] = [
                    {"type": "text", "text": fc, "cache_control": {"type": "ephemeral"}}
                ]
                log("✅ 无 system → 注入第一条 user message")
            elif isinstance(fc, list):
                for block in fc:
                    if block.get("type") == "text":
                        block["cache_control"] = {"type": "ephemeral"}
                        log("✅ 无 system → 注入第一条 user message")
                        break
    
    anthropic_data["messages"] = converted_messages
    
    for param in ("temperature", "top_p", "stop_sequences", "metadata", "thinking"):
        if param in data:
            anthropic_data[param] = data[param]
    
    return anthropic_data


# ═══════════════════════════════════════════════════════════════════
#  OpenAI 格式缓存注入（修复版）
# ═══════════════════════════════════════════════════════════════════

def inject_cache_control_openai(data):
    """
    为 OpenAI 格式注入缓存控制
    
    ⚠️ 注意：OpenAI 原生 API 不直接支持 cache_control
    这个函数做了两件事：
    1. 在消息内容中尝试添加 cache_control（如果上游支持）
    2. 添加必要的请求头
    """
    messages = data.get("messages", [])
    injected = False
    
    # 方法1: 尝试在 system 消息中注入
    for msg in messages:
        if msg.get("role") == "system":
            content = msg.get("content", "")
            if isinstance(content, str):
                msg["content"] = [
                    {"type": "text", "text": content, "cache_control": {"type": "ephemeral"}}
                ]
                injected = True
                log("✅ OpenAI: 注入 system message cache_control")
            elif isinstance(content, list):
                for block in content:
                    if block.get("type") == "text":
                        block["cache_control"] = {"type": "ephemeral"}
                        injected = True
                        log("✅ OpenAI: 注入 system block cache_control")
                        break
            break
    
    # 方法2: 如果没有 system，在第一条 user 消息中注入
    if not injected:
        for msg in messages:
            if msg.get("role") == "user":
                content = msg.get("content", "")
                if isinstance(content, str):
                    msg["content"] = [
                        {"type": "text", "text": content, "cache_control": {"type": "ephemeral"}}
                    ]
                    injected = True
                    log("✅ OpenAI: 注入第一条 user message cache_control")
                elif isinstance(content, list):
                    for block in content:
                        if block.get("type") == "text":
                            block["cache_control"] = {"type": "ephemeral"}
                            injected = True
                            log("✅ OpenAI: 注入 user content block cache_control")
                            break
                break
    
    # 方法3: 尝试添加 extra_body（部分中转站支持）
    if not injected:
        # 一些中转站可能支持通过 extra_body 传递缓存参数
        data["extra_body"] = data.get("extra_body", {})
        data["extra_body"]["cache"] = True
        injected = True
        log("✅ OpenAI: 尝试通过 extra_body.cache 启用缓存")
    
    log(f"{'✅' if injected else '⚠️'} OpenAI 缓存注入: {'成功' if injected else '失败'}")
    return injected


# ═══════════════════════════════════════════════════════════════════
#  流式响应转换器
# ═══════════════════════════════════════════════════════════════════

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


# ═══════════════════════════════════════════════════════════════════
#  请求头构建
# ═══════════════════════════════════════════════════════════════════

def build_anthropic_headers(incoming_headers):
    """构建转发给 Anthropic 格式上游的请求头"""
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


def build_openai_headers(incoming_headers, enable_cache=True):
    """
    构建转发给 OpenAI 格式上游的请求头
    
    ⚠️ 关键修改：如果上游是 Anthropic 兼容的中转站，
    可能需要在请求头中添加 anthropic-beta
    """
    headers = {
        "Content-Type": "application/json",
        "Authorization": incoming_headers.get("Authorization", ""),
    }
    
    # ═══════════════════════════════════════════════════════════════
    #  关键修复：对于支持缓存的上游，添加必要的头
    # ═══════════════════════════════════════════════════════════════
    if enable_cache:
        # 检查是否已经有 anthropic-beta 头
        existing_beta = incoming_headers.get("anthropic-beta", "")
        
        if existing_beta:
            headers["anthropic-beta"] = existing_beta
        else:
            # 尝试添加 prompt caching 头
            headers["anthropic-beta"] = "prompt-caching-2024-07-31"
        
        log(f"📝 添加缓存头: anthropic-beta={headers['anthropic-beta']}")
    
    skip = {"host", "content-length", "content-type", "authorization", "anthropic-beta"}
    for k, v in incoming_headers:
        if k.lower() not in skip:
            headers[k] = v
    
    return headers


# ═══════════════════════════════════════════════════════════════════
#  响应处理
# ═══════════════════════════════════════════════════════════════════

def make_json_response(upstream_resp):
    """构建 JSON 响应"""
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
    """构建流式响应"""
    r = Response(generator_func(), status=200, content_type="text/event-stream")
    r.headers["X-Accel-Buffering"] = "no"
    r.headers["Cache-Control"] = "no-cache"
    r.headers["Access-Control-Allow-Origin"] = "*"
    r.headers["Access-Control-Allow-Headers"] = "*"
    return r


# ═══════════════════════════════════════════════════════════════════
#  模型检测
# ═══════════════════════════════════════════════════════════════════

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


# ═══════════════════════════════════════════════════════════════════
#  请求函数
# ═══════════════════════════════════════════════════════════════════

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
                import time
                time.sleep(1)
            else:
                raise
        except requests.exceptions.Timeout as e:
            log(f"⚠️ 超时错误 (尝试 {attempt + 1}/{retries})")
            if attempt < retries - 1:
                import time
                time.sleep(1)
            else:
                raise


# ═══════════════════════════════════════════════════════════════════
#  路由
# ═══════════════════════════════════════════════════════════════════

@app.route("/v1/messages", methods=["POST"])
def proxy_messages():
    """Anthropic 原生消息端点"""
    data = request.get_json(force=True)
    log(f"🔵 [Anthropic] model={data.get('model','?')} stream={data.get('stream',False)}")
    
    inject_cache_control_anthropic(data)
    headers = build_anthropic_headers(request.headers)
    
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
    """
    OpenAI 兼容端点
    """
    data = request.get_json(force=True)
    model = data.get("model", "")
    stream = data.get("stream", False)
    model_type = detect_model_type(model)
    
    log(f"🔵 [OpenAI] model={model} type={model_type} stream={stream}")
    
    if model_type == "anthropic":
        # Claude 模型 → 转换为 Anthropic 格式
        log(f"🔄 Claude 模型 → Anthropic 端点")
        
        anthropic_data = convert_openai_to_anthropic(data)
        headers = build_anthropic_headers(request.headers)
        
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
        # GPT 模型 → 需要判断上游是否支持缓存
        # 
        # 方案A: 如果上游是 Anthropic 兼容的中转站，可以尝试转换格式
        # 方案B: 如果上游是真正的 OpenAI API，则无法使用 cache_control
        #
        # 这里我们采用尝试方案：先尝试用 OpenAI 格式 + 缓存注入
        
        log(f"🔄 GPT 模型 → OpenAI 端点 (尝试缓存)")
        
        # 注入缓存控制
        inject_cache_control_openai(data)
        
        # 构建请求头（现在包含缓存头）
        headers = build_openai_headers(request.headers, enable_cache=True)
        
        try:
            resp = make_request(
                "POST",
                f"{UPSTREAM}/v1/chat/completions",
                headers=headers, json=data,
                stream=stream, timeout=120
            )
            log(f"🟢 OpenAI 上游响应 status={resp.status_code}")
            
            # 检查响应中是否有缓存相关信息
            if resp.status_code == 200:
                try:
                    resp_data = resp.json()
                    usage = resp_data.get("usage", {})
                    cache_tokens = usage.get('cache_read_input_tokens', 0) or usage.get('prompt_tokens_details', {}).get('cached_tokens', 0)
                    if cache_tokens:
                        log(f"🎉 缓存命中! 读取了 {cache_tokens} 个缓存 tokens")
                except:
                    pass
                    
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
    """嵌入端点"""
    data = request.get_json(force=True)
    log(f"🔵 [Embeddings] model={data.get('model','?')}")
    
    headers = build_openai_headers(request.headers, enable_cache=False)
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
    """其他端点 - 直接透传"""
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


# ═══════════════════════════════════════════════════════════════════
#  启动
# ═══════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    print("=" * 60, flush=True)
    print("  🤖 智能缓存代理 v6 (GPT 缓存支持)", flush=True)
    print("  代理已禁用，避免系统代理干扰", flush=True)
    print("  HTTP 地址: http://localhost:8080", flush=True)
    print("=" * 60, flush=True)
    app.run(host="0.0.0.0", port=8080, debug=False, threaded=True)