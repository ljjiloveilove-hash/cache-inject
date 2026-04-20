import datetime
import json
import os
import time
import uuid
import threading
import sys
import re
import requests
from flask import Flask, Response, request

app = Flask(__name__)

UPSTREAM = "https://pro.gemai.cc"

DEFAULT_MAX_TOKENS = 32768


# ═══════════════════════════════════════════════════════════════════
#  🔧 模型名称映射表（有用的功能）
# ═══════════════════════════════════════════════════════════════════
MODEL_NAME_MAPPING = {
    "claude-opus-4-6": "claude-opus-4-6",
    "claude-sonnet-4-6": "claude-sonnet-4-6",
    "claude-haiku-4-5-20251001": "claude-haiku-4-5-20251001",
}

def normalize_model_name(model_name):
    """标准化模型名称"""
    if not model_name:
        return "claude-haiku-4-5-20251001"
    if model_name in MODEL_NAME_MAPPING:
        return MODEL_NAME_MAPPING[model_name]
    return model_name

# ═══════════════════════════════════════════════════════════════════
#  文件格式自动转换器（修复 CherryStudio 的文件格式问题）
# ═══════════════════════════════════════════════════════════════════

def parse_cherrystudio_file_format(text):
    """
    解析 CherryStudio 的文件格式
    格式: "filename.txt\nfile content"
    返回: (filename, file_content) 或 None
    """
    if '\n' not in text:
        return None
    
    lines = text.split('\n', 1)
    if len(lines) < 2:
        return None
    
    filename_candidate = lines[0].strip()
    file_content = lines[1]
    
    # 检查第一行是否像文件名（包含扩展名）
    filename_pattern = r'^[\w\-\.]+\.\w+$'
    if re.match(filename_pattern, filename_candidate):
        return filename_candidate, file_content
    
    return None


def convert_content_blocks(content_list):
    if not isinstance(content_list, list):
        return content_list
    
    converted = []
    
    for block in content_list:
        if block.get("type") == "text":
            text = block.get("text", "")
            result = parse_cherrystudio_file_format(text)
            
            if result:
                filename, file_content = result
                # 转换为清晰的分隔格式，末尾添加两个换行以空行分隔不同文件
                formatted_text = f"【文件: {filename}】\n{file_content}\n\n"
                converted.append({
                    "type": "text",
                    "text": formatted_text
                })
                log(f"✅ 格式化文件: {filename} ({len(file_content)} 字符)")
            else:
                # 普通文本，保留原样
                converted.append(dict(block))
        else:
            # 其他类型的块（image, document 等），直接保留
            converted.append(dict(block))
    
    return converted
# ═══════════════════════════════════════════════════════════════════
#  聊天记录保存器（有用的功能）
# ═══════════════════════════════════════════════════════════════════

class ChatLogger:
    def __init__(self, log_dir="chat_logs"):
        self.log_dir = log_dir
        self.current_conversation = []
        self.lock = threading.Lock()
        if not os.path.exists(log_dir):
            os.makedirs(log_dir)
    
    def get_log_filename(self):
        today = datetime.datetime.now().strftime("%Y-%m-%d")
        return os.path.join(self.log_dir, f"chat_{today}.txt")
    
    def add_user_message(self, content, model=None):
        with self.lock:
            self.current_conversation.append({
                "role": "user", "content": content, "model": model,
                "time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            })
    
    def add_assistant_message(self, content, thinking=None, model=None, usage=None):
        with self.lock:
            self.current_conversation.append({
                "role": "assistant", "content": content, "thinking": thinking,
                "model": model, "usage": usage,
                "time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            })
    
    def save_conversation(self):
        if not self.current_conversation:
            return
        with self.lock:
            try:
                with open(self.get_log_filename(), "a", encoding="utf-8") as f:
                    f.write("═" * 60 + "\n")
                    f.write(f"📅 {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
                    f.write(f"💬 {len(self.current_conversation)} 条消息\n")
                    f.write("═" * 60 + "\n\n")
                    for msg in self.current_conversation:
                        role = msg.get("role", "unknown")
                        content = msg.get("content", "")
                        thinking = msg.get("thinking", "")
                        model = msg.get("model", "")
                        time_str = msg.get("time", "")
                        usage = msg.get("usage", {})
                        if role == "user":
                            f.write(f"👤 【用户】 {time_str}\n   {content[:200]}\n")
                        elif role == "assistant":
                            f.write(f"🤖 【AI】 {time_str} | {model}\n")
                            if thinking:
                                f.write(f"   💭 {thinking[:100]}...\n")
                            f.write(f"   📝 {content[:200]}...\n")
                            if usage:
                                f.write(f"   📊 {usage.get('input_tokens',0)}→{usage.get('output_tokens',0)}\n")
                        f.write("\n")
                log(f"💾 已保存: {self.get_log_filename()}")
            except Exception as e:
                log(f"⚠️ 保存失败: {str(e)}")
            self.current_conversation = []

chat_logger = ChatLogger()


# ═══════════════════════════════════════════════════════════════════
#  全局 Session
# ═══════════════════════════════════════════════════════════════════

for proxy_var in ["http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "all_proxy"]:
    os.environ.pop(proxy_var, None)

global_session = requests.Session()
global_session.trust_env = False


# ═══════════════════════════════════════════════════════════════════
#  日志工具
# ═══════════════════════════════════════════════════════════════════

def log(msg):
    now = datetime.datetime.now().strftime("%H:%M:%S")
    print(f"[{now}] {msg}", flush=True)


# ═══════════════════════════════════════════════════════════════════
#  Token 计数器 & 成本统计
# ═══════════════════════════════════════════════════════════════════

class TokenCounter:
    def __init__(self):
        self.session_input = self.session_output = 0
        self.session_cache_read = self.session_cache_write = 0
        self.session_thinking_tokens = self.session_requests = 0
        self.session_cost = 0.0
        self.lock = threading.Lock()
    
    def update_from_response(self, usage):
        if not usage:
            return 0, 0, 0, 0, 0
        input_tokens = usage.get("input_tokens", 0)
        output_tokens = usage.get("output_tokens", 0)
        cache_read = usage.get("cache_read_input_tokens", 0)
        cache_write = usage.get("cache_creation_input_tokens", 0)
        thinking_tokens = usage.get("thinking_tokens", 0)
        with self.lock:
            self.session_input += input_tokens
            self.session_output += output_tokens
            self.session_cache_read += cache_read
            self.session_cache_write += cache_write
            self.session_thinking_tokens += thinking_tokens
            self.session_requests += 1
            cost = (input_tokens * 3 + output_tokens * 15 + cache_write * 3.75 + cache_read * 0.3 + thinking_tokens * 0.03) / 1_000_000
            self.session_cost += cost
        return input_tokens, output_tokens, cache_read, cache_write, thinking_tokens
    
    def get_stats(self):
        with self.lock:
            return {
                "requests": self.session_requests,
                "input": self.session_input,
                "output": self.session_output,
                "cache_read": self.session_cache_read,
                "cache_write": self.session_cache_write,
                "cost": f"${self.session_cost:.4f}"
            }

token_counter = TokenCounter()


# ═══════════════════════════════════════════════════════════════════
#  缓存自动刷新器（v13 稳定版）
# ═══════════════════════════════════════════════════════════════════

class CacheRefresher:
    def __init__(self, interval=240):
        self.interval = interval
        self.last_request_headers = None
        self.last_request_time = None
        self.last_request_model = None
        self.lock = threading.Lock()
        self.running = True
        self._line_count = 0
        self.enabled = True
        thread = threading.Thread(target=self._run, daemon=True)
        thread.start()
        log("🔄 缓存刷新器已启动（每4分钟续命）")
    
    def update(self, json_data, headers):
        with self.lock:
            self.last_request_headers = headers
            self.last_request_time = time.time()
            self.last_request_model = json_data.get("model", "claude-haiku-4-5-20251001")
    
    def _print_countdown(self):
        if not self.last_request_time:
            return
        elapsed = time.time() - self.last_request_time
        remaining = max(0, self.interval - elapsed)
        mins, secs = int(remaining // 60), int(remaining % 60)
        if self._line_count > 0:
            sys.stdout.write("\033[{0}A".format(self._line_count))
            sys.stdout.write("\033[2K")
            sys.stdout.flush()
        now = datetime.datetime.now().strftime("%H:%M:%S")
        print(f"\r[{now}] ⏱️ {mins:02d}:{secs:02d}", flush=True)
        self._line_count = 1
    
    def _run(self):   
        while self.running:
            time.sleep(1)
            if not self.enabled:
                continue
            with self.lock:
                if not self.last_request_headers:
                    continue
                elapsed = time.time() - self.last_request_time
                if elapsed < self.interval:
                    self._print_countdown()
                    continue
                headers = dict(self.last_request_headers)
                refresh_model = "claude-haiku-4-5-20251001"
                self.last_request_time = time.time()
            
            refresh_json = {
                "model": refresh_model,
                "max_tokens": 8,
                "messages": [
                    {"role": "user", "content": [{"type": "text", "text": ".", "cache_control": {"type": "ephemeral"}}]}
                ],
            }
            try:
                resp = global_session.post(
                    f"{UPSTREAM}/v1/messages",
                    headers=headers, json=refresh_json, timeout=30,
                    proxies={"http": None, "https": None}
                )
                if resp.status_code == 200:
                    try:
                        usage = resp.json().get("usage", {})
                        cache_read = usage.get("cache_read_input_tokens", 0)
                        cache_write = usage.get("cache_creation_input_tokens", 0)
                        input_tokens = usage.get("input_tokens", 0)
                        
                        if cache_read > 0:
                            log(f"✅ 续命成功: 读={cache_read} 写={cache_write} 输入={input_tokens}")
                        elif cache_write > 0:
                            log(f"✅ 续命更新: 写={cache_write} 输入={input_tokens}")
                        else:
                            log(f"⚠️ 续命无缓存: 输入={input_tokens}")
                    except:
                        log(f"✅ 续命完成")
                else:
                    log(f"⚠️ 续命失败: {resp.status_code}")
            except Exception as e:
                log(f"⚠️ 续命请求异常: {str(e)}")

refresher = CacheRefresher(interval=240)


# ═══════════════════════════════════════════════════════════════════
#  缓存注入函数（v13 稳定版）
# ═══════════════════════════════════════════════════════════════════

def inject_cache_control_anthropic(data):
    messages = data.get("messages", [])
    if data.get("system"):
        system = data["system"]
        if isinstance(system, str):
            data["system"] = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
        elif isinstance(system, list):
            for block in system:
                if block.get("type") == "text":
                    block["cache_control"] = {"type": "ephemeral"}
                    break
            else:
                system.append({"type": "text", "text": "", "cache_control": {"type": "ephemeral"}})
        return
    
    # 注入到倒数第二条用户消息
    user_indices = [i for i, m in enumerate(messages) if m.get("role") == "user"]
    if user_indices:
        idx = user_indices[-2] if len(user_indices) > 1 else user_indices[-1]
        msg = messages[idx]
        content = msg.get("content", "")
        if isinstance(content, str):
            msg["content"] = [{"type": "text", "text": content, "cache_control": {"type": "ephemeral"}}]
        elif isinstance(content, list):
            for block in content:
                if block.get("type") in ("text", "image", "document"):
                    block["cache_control"] = {"type": "ephemeral"}
                    break
            else:
                content.append({"type": "text", "text": "", "cache_control": {"type": "ephemeral"}})


def convert_openai_to_anthropic(data):
    model = data.get("model", "claude-haiku-4-5-20251001")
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
        if role in ("user", "assistant"):
            if role == "user" and isinstance(content, list):
                content = convert_content_blocks(content)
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
    
    # 注入缓存到系统提示
    if system_content:
        if isinstance(anthropic_data["system"], str):
            anthropic_data["system"] = [{"type": "text", "text": system_content, "cache_control": {"type": "ephemeral"}}]
        elif isinstance(anthropic_data["system"], list):
            for block in anthropic_data["system"]:
                if block.get("type") == "text":
                    block["cache_control"] = {"type": "ephemeral"}
                    break
            else:
                anthropic_data["system"].append({"type": "text", "text": "", "cache_control": {"type": "ephemeral"}})
    else:
        # 注入到倒数第二条消息
        user_indices = [i for i, m in enumerate(converted_messages) if m.get("role") == "user"]
        if user_indices:
            idx = user_indices[-2] if len(user_indices) > 1 else user_indices[-1]
            msg = converted_messages[idx]
            content = msg.get("content", "")
            if isinstance(content, str):
                msg["content"] = [{"type": "text", "text": content, "cache_control": {"type": "ephemeral"}}]
            elif isinstance(content, list):
                for block in content:
                    if block.get("type") in ("text", "image", "document"):
                        block["cache_control"] = {"type": "ephemeral"}
                        break
                else:
                    content.append({"type": "text", "text": "", "cache_control": {"type": "ephemeral"}})
    
    for param in ("temperature", "top_p", "stop_sequences", "metadata", "thinking"):
        if param in data:
            anthropic_data[param] = data[param]
    return anthropic_data


# ═══════════════════════════════════════════════════════════════════
#  流式响应转换器（v13 稳定版）
# ═══════════════════════════════════════════════════════════════════

class AnthropicStreamConverter:
    def __init__(self):
        self.msg_id = None
        self.model = "claude"
        self.has_thinking = False
        self.thinking_buffer = ""
        self.content_buffer = ""
    
    def make_chunk(self, delta=None, finish_reason=None):
        delta = delta or {}
        body = {
            "id": self.msg_id or f"chatcmpl-{uuid.uuid4().hex[:8]}",
            "object": "chat.completion.chunk",
            "created": int(datetime.datetime.now().timestamp()),
            "model": self.model,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}]
        }
        return b"data: " + json.dumps(body, ensure_ascii=False).encode("utf-8") + b"\n\n"
    
    def parse_and_convert(self, raw_bytes):
        text = raw_bytes.decode("utf-8", errors="replace")
        for seg in text.split("\n\n"):
            seg = seg.strip()
            if not seg:
                continue
            event_name, data_str = "", ""
            for line in seg.split("\n"):
                line = line.rstrip("\r")
                if line.startswith("event:"):
                    event_name = line[6:].strip()
                elif line.startswith("data:"):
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
            elif chunk_type == "content_block_start":
                block = data.get("content_block", {})
                if block.get("type") == "thinking":
                    self.has_thinking = True
                    
            elif chunk_type == "content_block_delta":
                delta = data.get("delta", {})
                delta_type = delta.get("type", "")
                if delta_type == "thinking_delta":
                    thinking_text = delta.get("thinking", "")
                    if thinking_text:
                        self.thinking_buffer += thinking_text
                        # 打印思维链到终端
                        print(f"💭 {thinking_text}", end="", flush=True)
                elif delta_type == "text_delta":
                    text_content = delta.get("text", "")
                    if text_content:
                        self.content_buffer += text_content
                        yield self.make_chunk({"content": text_content})
            elif chunk_type == "message_delta":
                delta = data.get("delta", {})
                yield self.make_chunk({}, finish_reason=delta.get("stop_reason", "end_turn"))
            elif chunk_type == "message_stop":
                yield b"data: [DONE]\n\n"
                if self.has_thinking and self.thinking_buffer:
                    log(f"💭 思维链: {len(self.thinking_buffer)} 字符")

    def reset(self):
        self.msg_id = None
        self.model = "claude"
        self.has_thinking = False
        self.thinking_buffer = ""
        self.content_buffer = ""


# ═══════════════════════════════════════════════════════════════════
#  请求处理函数
# ═══════════════════════════════════════════════════════════════════

def build_anthropic_headers(incoming_headers):
    headers = {
        "Content-Type": "application/json",
        "anthropic-version": "2023-06-01",
        "Accept": "application/json",
        "User-Agent": "Mozilla/5.0",
    }
    skip_keys = {"host", "content-length", "content-type", "accept-encoding", "connection"}
    for k, v in dict(incoming_headers).items():
        k_lower = k.lower()
        if k_lower == "authorization":
            headers["Authorization"] = v
        elif k_lower not in skip_keys:
            headers[k] = v
    if "anthropic-beta" not in headers:
        headers["anthropic-beta"] = "prompt-caching-2024-07-31"
    return headers


def make_json_response(upstream_resp):
    try:
        body = upstream_resp.json()
        usage = body.get("usage", {})
        input_t, output_t, cache_r, cache_w, thinking_t = token_counter.update_from_response(usage)
        log(f"📊 {input_t}→{output_t} tokens | 💾 读={cache_r} 写={cache_w}")
        r = Response(json.dumps(body), status=upstream_resp.status_code, content_type="application/json")
    except Exception as e:
        log(f"⚠️ 响应解析错误: {str(e)}")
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


def make_request(method, url, headers=None, json=None, stream=False, timeout=120, retries=3):
    for attempt in range(retries):
        try:
            resp = global_session.request(
                method=method, url=url, headers=headers, json=json,
                stream=stream, timeout=timeout,
                proxies={"http": None, "https": None}
            )
            if resp.status_code != 200:
                log(f"🔴 status={resp.status_code}: {resp.text[:100]}")
            return resp
        except requests.exceptions.ConnectionError as e:
            log(f"⚠️ 连接错误 ({attempt+1}/{retries}): {str(e)[:60]}")
            if attempt < retries - 1:
                time.sleep(2)
            else:
                raise
        except requests.exceptions.Timeout as e:
            log(f"⚠️ 超时 ({attempt+1}/{retries})")
            if attempt < retries - 1:
                time.sleep(2)
            else:
                raise


# ═══════════════════════════════════════════════════════════════════
#  API 路由
# ═══════════════════════════════════════════════════════════════════

@app.route("/v1/messages", methods=["POST"])
def proxy_messages():
    data = request.get_json(force=True)
    log(f"🔵 Anthropic: {data.get('model','?')} stream={data.get('stream',False)}")
    inject_cache_control_anthropic(data)
    headers = build_anthropic_headers(request.headers)
    refresher.update(data, headers)
    try:
        resp = make_request("POST", f"{UPSTREAM}/v1/messages", headers=headers, json=data, stream=data.get("stream", False))
    except Exception as e:
        return Response(json.dumps({"error": {"type": "api_error", "message": str(e)}}), status=502)
    if resp.status_code != 200:
        return Response(resp.content, status=resp.status_code)
    if data.get("stream", False):
        converter = AnthropicStreamConverter()
        def generate():
            try:
                for raw in resp.iter_content(chunk_size=None):
                    for chunk in converter.parse_and_convert(raw):
                        yield chunk
            finally:
                log("✅ 流式结束")
        return make_stream_response(generate)
    else:
        return make_json_response(resp)


@app.route("/v1/chat/completions", methods=["POST"])
def proxy_chat_completions():
    data = request.get_json(force=True)
    original_model = data.get("model", "")
    model = normalize_model_name(original_model)
    if model != original_model:
        log(f"🔄 模型映射: {original_model} → {model}")
        data["model"] = model
    stream = data.get("stream", False)
    log(f"🔵 OpenAI: {model} stream={stream}")
    anthropic_data = convert_openai_to_anthropic(data)
    headers = build_anthropic_headers(request.headers)
    refresher.update(anthropic_data, headers)
    try:
        resp = make_request("POST", f"{UPSTREAM}/v1/messages", headers=headers, json=anthropic_data, stream=stream)
    except Exception as e:
        return Response(json.dumps({"error": {"type": "api_error", "message": str(e)}}), status=502)
    if resp.status_code != 200:
        return Response(resp.content, status=resp.status_code)
    if stream:
        converter = AnthropicStreamConverter()
        def generate():
            try:
                for raw in resp.iter_content(chunk_size=None):
                    for chunk in converter.parse_and_convert(raw):
                        yield chunk
            finally:
                chat_logger.add_user_message("[stream]", model=model)
                chat_logger.add_assistant_message(converter.content_buffer, thinking=converter.thinking_buffer, model=model)
                chat_logger.save_conversation()
                log("✅ 结束，已保存")
        return make_stream_response(generate)
    else:
        return make_json_response(resp)


@app.route("/v1/embeddings", methods=["POST"])
def proxy_embeddings():
    data = request.get_json(force=True)
    headers = {"Content-Type": "application/json", "Authorization": request.headers.get("Authorization", ""), "User-Agent": "Mozilla/5.0"}
    try:
        resp = make_request("POST", f"{UPSTREAM}/v1/embeddings", headers=headers, json=data, timeout=60)
        return make_json_response(resp)
    except Exception as e:
        return Response(json.dumps({"error": {"type": "api_error", "message": str(e)}}), status=502)


@app.route("/v1/models", methods=["GET"])
def list_models():
    """返回模型列表"""
    models = [
        {"id": "claude-opus-4-6", "object": "model", "owned_by": "anthropic"},
        {"id": "claude-sonnet-4-6", "object": "model", "owned_by": "anthropic"},
        {"id": "claude-haiku-4-5-20251001", "object": "model", "owned_by": "anthropic"},
    ]
    return Response(json.dumps({"object": "list", "data": {"models": models}}), status=200, content_type="application/json")


@app.route("/stats", methods=["GET"])
def get_stats():
    return Response(json.dumps({"success": True, "stats": token_counter.get_stats()}), status=200)


@app.route("/stats/reset", methods=["POST"])
def reset_stats():
    token_counter.session_input = token_counter.session_output = 0
    token_counter.session_cache_read = token_counter.session_cache_write = 0
    token_counter.session_thinking_tokens = token_counter.session_requests = 0
    token_counter.session_cost = 0.0
    return Response(json.dumps({"success": True, "message": "统计已重置"}), status=200)


@app.route("/<path:path>", methods=["GET", "POST", "OPTIONS", "DELETE", "PUT"])
def proxy_other(path):
    url = f"{UPSTREAM}/{path}"
    headers = dict(request.headers)
    headers.pop("Host", None)
    if request.method == "OPTIONS":
        r = Response("", status=200)
    else:
        try:
            resp = make_request(method=request.method, url=url, headers=headers, json=request.get_json(silent=True), timeout=60)
            r = Response(resp.content, status=resp.status_code, content_type=resp.headers.get("Content-Type", "application/json"))
        except Exception as e:
            r = Response(json.dumps({"error": {"type": "api_error", "message": str(e)}}), status=502)
    r.headers["Access-Control-Allow-Origin"] = "*"
    r.headers["Access-Control-Allow-Headers"] = "*"
    r.headers["Access-Control-Allow-Methods"] = "*"
    return r


if __name__ == "__main__":
    print("=" * 50, flush=True)
    print("  🤖 智能缓存代理 v14 (稳定版)", flush=True)
    print("=" * 50, flush=True)
    print("  📡 http://localhost:8080", flush=True)
    print("  📊 GET /stats", flush=True)
    print("=" * 50, flush=True)
    app.run(host="0.0.0.0", port=8080, debug=False, threaded=True)
