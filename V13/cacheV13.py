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


# ═══════════════════════════════════════════════════════════════════
#  全局 Session（复用连接池）
# ═══════════════════════════════════════════════════════════════════

# 禁用代理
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
    """Token 计数器，用于估算和统计"""
    
    def __init__(self):
        self.total_input = 0
        self.total_output = 0
        self.total_cache_read = 0
        self.total_cache_write = 0
        self.total_thinking_tokens = 0
        self.total_requests = 0
        self.total_cost = 0.0
        self.lock = threading.Lock()
        self.reset_session_stats()
        self.last_reset_date = datetime.date.today()
    
    def reset_session_stats(self):
        self.session_input = 0
        self.session_output = 0
        self.session_cache_read = 0
        self.session_cache_write = 0
        self.session_thinking_tokens = 0
        self.session_requests = 0
        self.session_cost = 0.0
    
    def estimate_tokens(self, text):
        """简单估算 token 数量"""
        if not text:
            return 0
        if isinstance(text, list):
            return sum(self.estimate_tokens(item) for item in text)
        if isinstance(text, dict):
            return sum(self.estimate_tokens(v) for v in text.values())
        text = str(text)
        chinese_chars = sum(1 for c in text if '\u4e00' <= c <= '\u9fff')
        other_chars = len(text) - chinese_chars
        return chinese_chars + other_chars // 4
    
    def estimate_request_tokens(self, json_data):
        total = 0
        messages = json_data.get("messages", [])
        for msg in messages:
            total += self.estimate_tokens(msg.get("content", ""))
        if json_data.get("system"):
            total += self.estimate_tokens(json_data["system"])
        return total
    
    def update_from_response(self, usage):
        if not usage:
            return 0, 0, 0, 0, 0
        
        input_tokens = usage.get("input_tokens", 0)
        output_tokens = usage.get("output_tokens", 0)
        cache_read = usage.get("cache_read_input_tokens", 0)
        cache_write = usage.get("cache_creation_input_tokens", 0)
        thinking_tokens = usage.get("thinking_tokens", 0)
        
        with self.lock:
            self.total_input += input_tokens
            self.total_output += output_tokens
            self.total_cache_read += cache_read
            self.total_cache_write += cache_write
            self.total_thinking_tokens += thinking_tokens
            self.total_requests += 1
            
            self.session_input += input_tokens
            self.session_output += output_tokens
            self.session_cache_read += cache_read
            self.session_cache_write += cache_write
            self.session_thinking_tokens += thinking_tokens
            self.session_requests += 1
            
            cost = (input_tokens * 3 + output_tokens * 15 + 
                    cache_write * 3.75 + cache_read * 0.3 + 
                    thinking_tokens * 0.03) / 1_000_000
            self.total_cost += cost
            self.session_cost += cost
        
        return input_tokens, output_tokens, cache_read, cache_write, thinking_tokens
    
    def format_cost(self, cost):
        if cost < 0.01:
            return f"${cost:.4f}"
        elif cost < 1:
            return f"${cost:.2f}"
        else:
            return f"${cost:,.2f}"
    
    def report_session_stats(self):
        with self.lock:
            log(f"📊 本会话统计:")
            log(f"   ├─ 请求数: {self.session_requests}")
            log(f"   ├─ 输入: {self.session_input:,} tokens")
            log(f"   ├─ 输出: {self.session_output:,} tokens")
            if self.session_thinking_tokens > 0:
                log(f"   ├─ 思维链: {self.session_thinking_tokens:,} tokens")
            log(f"   ├─ 缓存读: {self.session_cache_read:,} tokens")
            log(f"   ├─ 缓存写: {self.session_cache_write:,} tokens")
            log(f"   └─ 费用: {self.format_cost(self.session_cost)}")
    
    def check_daily_reset(self):
        today = datetime.date.today()
        if today > self.last_reset_date:
            log(f"📅 新的一天！昨天统计已保存")
            self.report_session_stats()
            self.reset_session_stats()
            self.last_reset_date = today
    
    def get_stats(self):
        with self.lock:
            return {
                "input": self.session_input,
                "output": self.session_output,
                "thinking": self.session_thinking_tokens,
                "cache_read": self.session_cache_read,
                "cache_write": self.session_cache_write,
                "requests": self.session_requests,
                "cost": self.session_cost,
                "cost_formatted": self.format_cost(self.session_cost)
            }


token_counter = TokenCounter()


# ═══════════════════════════════════════════════════════════════════
#  缓存自动刷新器（最小化续命请求）
# ═══════════════════════════════════════════════════════════════════

class CacheRefresher:
    """缓存自动刷新器，每 interval 秒自动续命缓存"""
    
    def __init__(self, interval=240):
        self.interval = interval
        self.last_request_headers = None
        self.last_request_time = None
        self.last_request_model = None
        self.lock = threading.Lock()
        self.running = True
        self._line_count = 0
        self.enabled = True  # 可通过配置禁用
        
        thread = threading.Thread(target=self._run, daemon=True)
        thread.start()
        log("🔄 缓存刷新器已启动（每4分钟自动续命）")
    
    def update(self, json_data, headers):
        """更新缓存续命数据"""
        with self.lock:
            self.last_request_headers = headers
            self.last_request_time = time.time()
            self.last_request_model = json_data.get("model", "claude-haiku-4-5-20251001")
            estimated_tokens = token_counter.estimate_request_tokens(json_data)
            log(f"📝 请求规模: ~{estimated_tokens} tokens")
        
        self._print_countdown()
    
    def _print_countdown(self):
        """打印倒计时"""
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
            
            # 检查每日重置
            token_counter.check_daily_reset()
            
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
                refresh_model = self.last_request_model or "claude-haiku-4-5-20251001"
                # 重置时间，防止重复触发
                self.last_request_time = time.time()
            
            # 构建最小化续命请求（修复：使用文本类型而非 cache_control）
            minimal_json = {
                "model": refresh_model,
                "max_tokens": 1,
                "messages": [
                    {
                        "role": "user",
                        "content": "."
                    }
                ]
            }
            
            try:
                resp = global_session.post(
                    f"{UPSTREAM}/v1/messages",
                    headers=headers,
                    json=minimal_json,
                    timeout=30,
                    proxies={"http": None, "https": None}
                )
                
                now = datetime.datetime.now().strftime("%H:%M:%S")
                if resp.status_code == 200:
                    try:
                        resp_data = resp.json()
                        usage = resp_data.get("usage", {})
                        read_tokens = usage.get("cache_read_input_tokens", 0)
                        write_tokens = usage.get("cache_creation_input_tokens", 0)
                        input_tokens = usage.get("input_tokens", 0)
                        log(f"✅ 缓存已续命！续命消耗: 输入={input_tokens} 写={write_tokens} 读={read_tokens}")
                    except Exception:
                        log(f"✅ 缓存已续命！（minimal request）")
                else:
                    log(f"⚠️ 缓存续命失败 status={resp.status_code} body={resp.text[:100]}")
                        
            except Exception as e:
                now = datetime.datetime.now().strftime("%H:%M:%S")
                log(f"⚠️ 缓存续命出错: {str(e)[:80]}")


refresher = CacheRefresher(interval=240)


# ═══════════════════════════════════════════════════════════════════
#  缓存注入函数（修复版）
# ═══════════════════════════════════════════════════════════════════

def inject_cache_to_content(content):
    """注入 Claude 风格的 cache_control 参数（支持多模态）"""
    if isinstance(content, str):
        return [{"type": "text", "text": content, "cache_control": {"type": "ephemeral"}}]
    elif isinstance(content, list):
        # 找到最后一个有内容的块，注入缓存
        for i in range(len(content) - 1, -1, -1):
            block = content[i]
            block_type = block.get("type", "")
            # 支持 text, image, document 等类型
            if block_type in ("text", "image", "document"):
                block["cache_control"] = {"type": "ephemeral"}
                return True
        
        # 如果没有找到合适类型，在末尾添加空文本块
        content.append({"type": "text", "text": "", "cache_control": {"type": "ephemeral"}})
        return True
    return False


def inject_cache_control_anthropic(data):
    """为 Anthropic 格式注入缓存 - 修复：注入到系统提示或倒数第二条消息"""
    messages = data.get("messages", [])
    
    # 优先注入到系统提示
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
        log(f"✅ Anthropic: 注入 cache_control 到 system")
        return
    
    # 如果没有系统提示，注入到倒数第二条用户消息
    last_user_idx = -1
    for i in range(len(messages) - 1, -1, -1):
        if messages[i].get("role") == "user":
            last_user_idx = i
            break
    
    # 找到倒数第二条用户消息
    if last_user_idx > 0:
        msg = messages[last_user_idx - 1] if last_user_idx > 0 else messages[last_user_idx]
        content = msg.get("content", "")
        new_content = inject_cache_to_content(content)
        if new_content:
            msg["content"] = new_content
            log(f"✅ Anthropic: 注入 cache_control 到 messages[{last_user_idx - 1}]")
    elif last_user_idx == 0:
        # 只有一条用户消息，注入到那条
        msg = messages[0]
        content = msg.get("content", "")
        new_content = inject_cache_to_content(content)
        if new_content:
            msg["content"] = new_content
            log(f"✅ Anthropic: 注入 cache_control 到 messages[0]")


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
                system_content = "\n".join(b.get("text", "") for b in content if b.get("type") == "text")
            else:
                system_content = str(content)
        elif role in ("user", "assistant"):
            # 保持原有格式（包括多模态）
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
            anthropic_data["system"] = [{
                "type": "text",
                "text": system_content,
                "cache_control": {"type": "ephemeral"}
            }]
        elif isinstance(anthropic_data["system"], list):
            for block in anthropic_data["system"]:
                if block.get("type") == "text":
                    block["cache_control"] = {"type": "ephemeral"}
                    break
            else:
                anthropic_data["system"].append({
                    "type": "text",
                    "text": "",
                    "cache_control": {"type": "ephemeral"}
                })
        log(f"✅ OpenAI→Anthropic: 注入 cache_control 到 system")
    else:
        # 如果没有系统提示，注入到倒数第二条消息
        last_user_idx = -1
        for i in range(len(converted_messages) - 1, -1, -1):
            if converted_messages[i].get("role") == "user":
                last_user_idx = i
                break
        
        if last_user_idx > 0:
            msg = converted_messages[last_user_idx - 1]
            content = msg.get("content", "")
            new_content = inject_cache_to_content(content)
            if new_content:
                msg["content"] = new_content
                log(f"✅ OpenAI→Anthropic: 注入 cache_control 到 messages[{last_user_idx - 1}]")
    
    for param in ("temperature", "top_p", "stop_sequences", "metadata", "thinking"):
        if param in data:
            anthropic_data[param] = data[param]
    
    return anthropic_data


# ═══════════════════════════════════════════════════════════════════
#  流式响应转换器（支持思维链）
# ═══════════════════════════════════════════════════════════════════

class AnthropicStreamConverter:
    """Anthropic SSE 流式响应转 OpenAI 格式"""
    
    def __init__(self):
        self.msg_id = None
        self.model = "claude"
        self.has_thinking = False
        self.thinking_buffer = ""
        self.content_buffer = ""
    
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
            event_name = ""
            data_str = ""

            for line in lines:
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

            # 消息开始
            if chunk_type == "message_start":
                msg = data.get("message", {})
                self.msg_id = msg.get("id", f"chatcmpl-{uuid.uuid4().hex[:8]}")
                self.model = msg.get("model", data.get("model", "claude"))
                yield self.make_chunk({"role": "assistant", "content": ""})

            # 内容块开始
            elif chunk_type == "content_block_start":
                block = data.get("content_block", {})
                if block.get("type") == "thinking":
                    self.has_thinking = True

            # 内容块增量（核心处理）
            elif chunk_type == "content_block_delta":
                delta = data.get("delta", {})
                delta_type = delta.get("type", "")

                if delta_type == "thinking_delta":
                    # 思维链内容（默认不输出）
                    thinking_text = delta.get("thinking", "")
                    if thinking_text:
                        self.thinking_buffer += thinking_text

                elif delta_type == "text_delta":
                    text_content = delta.get("text", "")
                    if text_content:
                        self.content_buffer += text_content
                        yield self.make_chunk({"content": text_content})

            # 内容块结束
            elif chunk_type == "content_block_stop":
                pass

            # 消息增量
            elif chunk_type == "message_delta":
                delta = data.get("delta", {})
                stop_reason = delta.get("stop_reason", "end_turn")
                yield self.make_chunk({}, finish_reason=stop_reason)

            # 消息结束
            elif chunk_type == "message_stop":
                yield b"data: [DONE]\n\n"
                # 记录思维链统计
                if self.has_thinking and self.thinking_buffer:
                    log(f"💭 思维链完成: {len(self.thinking_buffer)} chars")
    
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
    """构建 Anthropic API 请求头"""
    existing_beta = ""
    
    if hasattr(incoming_headers, 'items'):
        existing_beta = incoming_headers.get("anthropic-beta", "") or ""
    elif isinstance(incoming_headers, dict):
        existing_beta = incoming_headers.get("anthropic-beta", "") or ""
    
    beta_parts = [p.strip() for p in existing_beta.split(",") if p.strip()]
    
    if "prompt-caching" not in existing_beta:
        beta_parts.append("prompt-caching-2024-07-31")
    
    beta_value = ",".join(beta_parts)
    
    headers = {
        "Content-Type": "application/json",
        "anthropic-version": "2023-06-01",
        "Accept": "application/json",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
    }
    
    # 复制原始请求头中的关键字段
    skip_keys = {"host", "content-length", "content-type", "accept-encoding", "connection"}
    
    if hasattr(incoming_headers, 'items'):
        for k, v in incoming_headers.items():
            k_lower = k.lower()
            if k_lower == "authorization":
                headers["Authorization"] = v
            elif k_lower == "anthropic-beta":
                headers["anthropic-beta"] = v
            elif k_lower not in skip_keys and k not in headers:
                headers[k] = v
    elif isinstance(incoming_headers, dict):
        for k, v in incoming_headers.items():
            k_lower = k.lower()
            if k_lower == "authorization":
                headers["Authorization"] = v
            elif k_lower == "anthropic-beta":
                headers["anthropic-beta"] = v
            elif k_lower not in skip_keys and k not in headers:
                headers[k] = v
    
    # 确保有 anthropic-beta
    if "anthropic-beta" not in headers:
        headers["anthropic-beta"] = "prompt-caching-2024-07-31"
    
    return headers


def make_json_response(upstream_resp):
    try:
        body = upstream_resp.json()
        
        usage = body.get("usage", {})
        input_t, output_t, cache_r, cache_w, thinking_t = token_counter.update_from_response(usage)
        
        # 检测思维链
        thinking_preview = None
        content = body.get("content", [])
        if isinstance(content, list):
            for block in content:
                if block.get("type") == "thinking":
                    thinking_text = block.get("thinking", "")
                    if thinking_text:
                        thinking_preview = thinking_text[:150] + "..." if len(thinking_text) > 150 else thinking_text
        
        log(f"📊 响应统计:")
        log(f"   ├─ 输入: {input_t:,} tokens")
        log(f"   ├─ 输出: {output_t:,} tokens")
        if thinking_t > 0 or thinking_preview:
            log(f"   ├─ 思维链: {thinking_t:,} tokens")
        log(f"   ├─ 缓存读: {cache_r:,} tokens")
        log(f"   └─ 缓存写: {cache_w:,} tokens")
        
        if thinking_preview:
            log(f"💭 思维链预览: {thinking_preview}")
        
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


def print_request_debug(data, headers):
    body_preview = json.dumps(data, ensure_ascii=False)
    if len(body_preview) > 500:
        body_preview = body_preview[:500] + "..."
    
    auth = headers.get("Authorization", "NOT SET")
    if len(auth) > 20:
        auth = auth[:20] + "..."
    
    log(f"📤 发送请求:")
    log(f"   Model: {data.get('model')}")
    log(f"   Auth: {auth}")
    log(f"   Body: {body_preview}")


ANTHROPIC_MODELS = {
    "claude", "claude-opus", "claude-sonnet", "claude-haiku",
    "claude-3", "claude-3.5", "claude-4", "claude-5",
    "claude-opus-4", "claude-sonnet-4",
}


def detect_model_type(model_name):
    model_lower = model_name.lower()
    for prefix in ANTHROPIC_MODELS:
        if model_lower.startswith(prefix) or prefix in model_lower:
            return "anthropic"
    return "openai"


SSL_VERIFY = True


def make_request(method, url, headers=None, json=None, stream=False, timeout=120, retries=3):
    for attempt in range(retries):
        try:
            resp = global_session.request(
                method=method,
                url=url,
                headers=headers,
                json=json,
                stream=stream,
                timeout=timeout,
                proxies={"http": None, "https": None},
                verify=SSL_VERIFY,
            )
            
            # 详细日志
            if resp.status_code != 200:
                log(f"🔴 上游响应 status={resp.status_code}")
                log(f"   Response: {resp.text[:200]}")
            
            return resp
        except requests.exceptions.ConnectionError as e:
            log(f"⚠️ 连接错误 (尝试 {attempt + 1}/{retries}): {str(e)[:100]}")
            if attempt < retries - 1:
                time.sleep(2)
            else:
                raise
        except requests.exceptions.Timeout as e:
            log(f"⚠️ 超时错误 (尝试 {attempt + 1}/{retries})")
            if attempt < retries - 1:
                time.sleep(2)
            else:
                raise


# ═══════════════════════════════════════════════════════════════════
#  API 路由
# ═══════════════════════════════════════════════════════════════════

@app.route("/v1/messages", methods=["POST"])
def proxy_messages():
    """Anthropic 原生端点"""
    data = request.get_json(force=True)
    log(f"🔵 [Anthropic] model={data.get('model','?')} stream={data.get('stream',False)}")
    
    inject_cache_control_anthropic(data)
    headers = build_anthropic_headers(request.headers)
    print_request_debug(data, headers)
    
    # 移除预热调用（可能导致 503）
    # warmer.warmup(headers)
    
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
    
    if resp.status_code != 200:
        return Response(
            resp.content,
            status=resp.status_code,
            content_type="application/json"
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
    """OpenAI 兼容端点"""
    data = request.get_json(force=True)
    model = data.get("model", "")
    stream = data.get("stream", False)
    model_type = detect_model_type(model)
    
    log(f"🔵 [OpenAI] model={model} type={model_type} stream={stream}")
    log(f"🔄 强制路由到 Anthropic 端点")
    
    anthropic_data = convert_openai_to_anthropic(data)
    anthropic_data["model"] = model
    headers = build_anthropic_headers(request.headers)
    print_request_debug(anthropic_data, headers)
    
    # 移除预热调用
    # warmer.warmup(headers)
    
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
    
    if resp.status_code != 200:
        return Response(
            resp.content,
            status=resp.status_code,
            content_type="application/json"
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


@app.route("/v1/embeddings", methods=["POST"])
def proxy_embeddings():
    data = request.get_json(force=True)
    log(f"🔵 [Embeddings] model={data.get('model','?')}")
    
    headers = {
        "Content-Type": "application/json",
        "Authorization": request.headers.get("Authorization", ""),
        "User-Agent": "Mozilla/5.0",
    }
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


@app.route("/stats", methods=["GET"])
def get_stats():
    stats = token_counter.get_stats()
    return Response(
        json.dumps({"success": True, "stats": stats}),
        status=200,
        content_type="application/json"
    )


@app.route("/stats/reset", methods=["POST"])
def reset_stats():
    token_counter.reset_session_stats()
    return Response(
        json.dumps({"success": True, "message": "统计已重置"}),
        status=200,
        content_type="application/json"
    )


@app.route("/refresher/enable", methods=["POST"])
def enable_refresher():
    refresher.enabled = True
    return Response(
        json.dumps({"success": True, "message": "缓存刷新器已启用"}),
        status=200,
        content_type="application/json"
    )


@app.route("/refresher/disable", methods=["POST"])
def disable_refresher():
    refresher.enabled = False
    return Response(
        json.dumps({"success": True, "message": "缓存刷新器已禁用"}),
        status=200,
        content_type="application/json"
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
    print("  🤖 智能缓存代理 v13 (Claude 缓存 + 思维链支持)", flush=True)
    print("=" * 60, flush=True)
    print("  📌 功能说明:", flush=True)
    print("  • 缓存注入到系统提示或倒数第二条消息", flush=True)
    print("  • 支持多模态内容（图片、文档等）", flush=True)
    print("  • 所有请求强制走 Anthropic 端点", flush=True)
    print("  • 续命请求已优化（不含 cache_control）", flush=True)
    print("  • 支持思维链 (thinking blocks)", flush=True)
    print("  • 每日自动统计 & 成本追踪", flush=True)
    print(f"  • max_tokens 默认 {DEFAULT_MAX_TOKENS}", flush=True)
    print("", flush=True)
    print("  📡 HTTP 地址: http://localhost:8080", flush=True)
    print("  📊 统计接口: GET /stats", flush=True)
    print("  🔄 重置统计: POST /stats/reset", flush=True)
    print("  ⏸️  禁用续命: POST /refresher/disable", flush=True)
    print("  ▶️  启用续命: POST /refresher/enable", flush=True)
    print("=" * 60, flush=True)
    app.run(host="0.0.0.0", port=8080, debug=False, threaded=True)