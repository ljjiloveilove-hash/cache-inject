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
# ═══════════════════════════════════════════════════════════════════
#  🔧 模型名称映射表
#  将各种格式的模型名统一映射到上游支持的格式
# ═══════════════════════════════════════════════════════════════════
MODEL_NAME_MAPPING = {
    # Opus 模型映射
    "claude-opus-4-6": "claude-opus-4-6",
    "claude-opus-3-5": "claude-opus-4-6",
    "claude-3-opus": "claude-opus-4-6",
    "claude-3-5-opus-20241022": "claude-opus-4-6",
    "claude-opus": "claude-opus-4-6",
    
    # Sonnet 模型映射
    "claude-sonnet-4-6": "claude-sonnet-4-6",
    "claude-sonnet-3-5": "claude-sonnet-4-6",
    "claude-3-sonnet": "claude-sonnet-4-6",
    "claude-3-5-sonnet-20241022": "claude-sonnet-4-6",
    "claude-sonnet": "claude-sonnet-4-6",
    
    # Haiku 模型映射
    "claude-haiku-4-5-20251001": "claude-haiku-4-5-20251001",
    "claude-haiku-3-5": "claude-haiku-4-5-20251001",
    "claude-3-haiku": "claude-haiku-4-5-20251001",
    "claude-3-5-haiku-20241022": "claude-haiku-4-5-20251001",
    "claude-haiku": "claude-haiku-4-5-20251001",
}

def normalize_model_name(model_name):
    """标准化模型名称"""
    if not model_name:
        return "claude-haiku-4-5-20251001"  # 默认模型
    
    # 精确匹配
    if model_name in MODEL_NAME_MAPPING:
        return MODEL_NAME_MAPPING[model_name]
    
    # 部分匹配（处理用户输入的变体）
    model_lower = model_name.lower()
    
    for key, value in MODEL_NAME_MAPPING.items():
        if key.lower() in model_lower or model_lower in key.lower():
            log(f"🔄 模型名映射: {model_name} → {value}")
            return value
    
    # 无法匹配时记录并返回原名
    log(f"⚠️ 未知模型名: {model_name}，将直接传递")
    return model_name

DEFAULT_MAX_TOKENS = 32768


# ═══════════════════════════════════════════════════════════════════
#  聊天记录保存器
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
                "role": "user",
                "content": content,
                "model": model,
                "time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            })
    
    def add_assistant_message(self, content, thinking=None, model=None, usage=None):
        with self.lock:
            self.current_conversation.append({
                "role": "assistant",
                "content": content,
                "thinking": thinking,
                "model": model,
                "usage": usage,
                "time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            })
    
    def save_conversation(self):
        if not self.current_conversation:
            return
        
        with self.lock:
            try:
                with open(self.get_log_filename(), "a", encoding="utf-8") as f:
                    f.write("═" * 60 + "\n")
                    f.write(f"📅 对话时间: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
                    f.write(f"💬 消息数: {len(self.current_conversation)}\n")
                    f.write("═" * 60 + "\n\n")
                    
                    for i, msg in enumerate(self.current_conversation, 1):
                        role = msg.get("role", "unknown")
                        content = msg.get("content", "")
                        thinking = msg.get("thinking", "")
                        model = msg.get("model", "")
                        usage = msg.get("usage", {})
                        time_str = msg.get("time", "")
                        
                        if role == "user":
                            f.write(f"👤 【用户】 {time_str}\n")
                            f.write(f"   模型: {model}\n")
                            f.write(f"   内容: {content}\n")
                        
                        elif role == "assistant":
                            f.write(f"🤖 【AI】 {time_str}\n")
                            f.write(f"   模型: {model}\n")
                            
                            if thinking:
                                f.write(f"   💭 思维链:\n")
                                f.write(f"   {'─' * 40}\n")
                                for line in thinking.split('\n'):
                                    f.write(f"   {line}\n")
                                f.write(f"   {'─' * 40}\n")
                            
                            f.write(f"   📝 回复:\n")
                            f.write(f"   {content}\n")
                            
                            if usage:
                                f.write(f"   📊 统计: 输入{usage.get('input_tokens',0)} | 输出{usage.get('output_tokens',0)} | 缓存读{usage.get('cache_read',0)} | 缓存写{usage.get('cache_write',0)}\n")
                        
                        f.write("\n")
                    
                    f.write("\n")
                
                log(f"💾 聊天记录已保存: {self.get_log_filename()}")
                
            except Exception as e:
                log(f"⚠️ 保存聊天记录失败: {str(e)}")
            
            self.current_conversation = []
    
    def clear(self):
        with self.lock:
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
#  缓存自动刷新器
# ═══════════════════════════════════════════════════════════════════

class CacheRefresher:
    def __init__(self, interval=240):
        self.interval = interval
        self.last_request_headers = None
        self.last_request_data = None
        self.last_request_time = None
        self.last_request_model = None
        self.lock = threading.Lock()
        self.running = True
        self._line_count = 0
        self.enabled = True
        
        thread = threading.Thread(target=self._run, daemon=True)
        thread.start()
        log("🔄 缓存刷新器已启动（每4分钟自动续命）")
    
    def update(self, json_data, headers):
        with self.lock:
            self.last_request_headers = headers
            self.last_request_data = json_data
            self.last_request_time = time.time()
            self.last_request_model = json_data.get("model", "claude-haiku-4-5-20251001")
            estimated_tokens = token_counter.estimate_request_tokens(json_data)
            log(f"📝 请求规模: ~{estimated_tokens} tokens")
        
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
                original_anthropic_data = self.last_request_data
                refresh_model = "claude-haiku-4-5-20251001"
                self.last_request_time = time.time()
            
            if original_anthropic_data:
                # ★★★ 修复：添加cache_control来续命缓存 ★★★
                refresh_json = {
                    "model": refresh_model,
                    "max_tokens": 8,
                    "messages": [
                        {"role": "user", "content": [{"type": "text", "text": ".", "cache_control": {"type": "ephemeral"}}]}
                    ],
                }
                log(f"🔄 缓存续命: 发送带缓存控制的最小化内容 (仅1 token)")
                # 不再携带系统提示
                
                try:
                    resp = global_session.post(
                        f"{UPSTREAM}/v1/messages",
                        headers=headers,
                        json=refresh_json,
                        timeout=30,
                        proxies={"http": None, "https": None}
                    )
                    
                    if resp.status_code == 200:
                        try:
                            resp_data = resp.json()
                            usage = resp_data.get("usage", {})
                            cache_read = usage.get("cache_read_input_tokens", 0)
                            cache_write = usage.get("cache_creation_input_tokens", 0)
                            input_tokens = usage.get("input_tokens", 0)
                            
                            log(f"📊 续命响应:")
                            log(f"   ├─ 输入: {input_tokens:,} tokens")
                            log(f"   ├─ 缓存读: {cache_read:,} tokens")
                            log(f"   ├─ 缓存写: {cache_write:,} tokens")
                            
                            if cache_read > 0:
                                log(f"✅ 缓存续命成功! (读取了 {cache_read} tokens)")
                            elif cache_write > 0:
                                log(f"✅ 缓存已更新 (写入了 {cache_write} tokens)")
                            else:
                                log(f"⚠️ 续命无缓存命中，可能已过期")
                        except Exception as e:
                            log(f"✅ 缓存续命响应已接收")
                    else:
                        log(f"⚠️ 缓存续命失败 status={resp.status_code}")
                        log(f"   响应内容: {resp.text[:200]}")
                                
                except Exception as e:
                    log(f"⚠️ 缓存续命出错: {str(e)[:80]}")
            else:
                log(f"⚠️ 无法续命：没有保存原始请求数据")

refresher = CacheRefresher(interval=240)


# ═══════════════════════════════════════════════════════════════════
#  文件格式自动转换器（修复 CherryStudio 的文件格式问题）
# ═══════════════════════════════════════════════════════════════════

def parse_cherrystudio_file_format(text):
    """
    解析 CherryStudio 的文件格式
    CherryStudio 发送的格式: "filename.txt\nfile content"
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
    """
    转换内容块列表
    将 CherryStudio 的 "filename.txt\ncontent" 格式转换为清晰的分隔格式
    """
    if not isinstance(content_list, list):
        return content_list
    
    converted = []
    
    for block in content_list:
        if block.get("type") == "text":
            text = block.get("text", "")
            result = parse_cherrystudio_file_format(text)
            
            if result:
                filename, file_content = result
                # 转换为清晰的分隔格式，文件名用特殊标记包裹
                formatted_text = f"【文件: {filename}】\n{file_content}"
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
#  缓存注入函数
# ═══════════════════════════════════════════════════════════════════

def inject_cache_to_content(content):
    """
    注入 cache_control 到内容块
    """
    if isinstance(content, str):
        return [{"type": "text", "text": content, "cache_control": {"type": "ephemeral"}}]
    elif isinstance(content, list):
        if len(content) == 0:
            content.append({"type": "text", "text": "", "cache_control": {"type": "ephemeral"}})
            return True
        
        # 找到最后一个块，添加缓存控制
        last_block = content[-1]
        last_block["cache_control"] = {"type": "ephemeral"}
        return True
    return False


def inject_cache_control_anthropic(data):
    """
    为 Anthropic 格式注入缓存
    """
    messages = data.get("messages", [])
    
    # 优先注入到系统提示
    if data.get("system"):
        system = data["system"]
        if isinstance(system, str):
            data["system"] = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
            log(f"✅ Anthropic: 注入 cache_control 到 system (str)")
        elif isinstance(system, list):
            if len(system) == 0:
                system.append({"type": "text", "text": "", "cache_control": {"type": "ephemeral"}})
                log(f"✅ Anthropic: 注入 cache_control 到 system (空list)")
            else:
                system[-1]["cache_control"] = {"type": "ephemeral"}
                log(f"✅ Anthropic: 注入 cache_control 到 system (list)")
        return
    
    # 如果没有系统提示，注入到最后一条用户消息
    last_user_idx = -1
    for i in range(len(messages) - 1, -1, -1):
        if messages[i].get("role") == "user":
            last_user_idx = i
            break
    
    if last_user_idx >= 0:
        msg = messages[last_user_idx]
        content = msg.get("content", "")
        if isinstance(content, str):
            msg["content"] = [{"type": "text", "text": content, "cache_control": {"type": "ephemeral"}}]
            log(f"✅ Anthropic: 注入 cache_control 到 messages[{last_user_idx}] (str→list)")
        elif isinstance(content, list):
            if len(content) == 0:
                content.append({"type": "text", "text": "", "cache_control": {"type": "ephemeral"}})
            else:
                # ★★★ 修复：不要修改最后一个块的内容，而是在最后一个块后面添加一个新块 ★★★
                content.append({
                    "type": "text",
                    "text": "",  # 空内容块用于缓存
                    "cache_control": {"type": "ephemeral"}
                })
            log(f"✅ Anthropic: 注入 cache_control 到 messages[{last_user_idx}] ({len(content)}个块)")

            
def convert_openai_to_anthropic(data):
    """将 OpenAI 格式转换为 Anthropic 格式"""
    model = data.get("model", "claude-sonnet-4-20250514")
    stream = data.get("stream", False)
    messages = data.get("messages", [])
    
    log(f"🔄 开始转换 OpenAI → Anthropic 格式")
    log(f"   原始消息数: {len(messages)}")
    
    system_content = ""
    converted_messages = []
    
    for msg_idx, msg in enumerate(messages):
        role = msg.get("role", "user")
        content = msg.get("content", "")
        
        log(f"   ─────────────────────────────")
        log(f"   消息[{msg_idx}] role={role}")
        
        if role == "system":
            if isinstance(content, list):
                system_content = "\n".join(b.get("text", "") for b in content if b.get("type") == "text")
            else:
                system_content = str(content)
            converted_messages.append({"role": role, "content": content})
        elif role in ("user", "assistant"):
            # 用户消息需要处理文件格式转换
            if role == "user" and isinstance(content, list):
                # 转换 CherryStudio 的文件格式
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
            anthropic_data["system"] = [{
                "type": "text",
                "text": system_content,
                "cache_control": {"type": "ephemeral"}
            }]
            log(f"✅ OpenAI→Anthropic: 注入 cache_control 到 system")
        elif isinstance(anthropic_data["system"], list):
            if len(anthropic_data["system"]) == 0:
                anthropic_data["system"].append({
                    "type": "text",
                    "text": "",
                    "cache_control": {"type": "ephemeral"}
                })
            else:
                anthropic_data["system"][-1]["cache_control"] = {"type": "ephemeral"}
            log(f"✅ OpenAI→Anthropic: 注入 cache_control 到 system")
    else:
        # ★★★ Sonnet/Opus 没有系统消息时的特殊处理 ★★★
        model_lower = model.lower()
        if "sonnet" in model_lower or "opus" in model_lower:
            # 为 Sonnet/Opus 添加默认系统提示
            default_system = "You are Claude, a helpful AI assistant."
            anthropic_data["system"] = [{
                "type": "text",
                "text": default_system,
                "cache_control": {"type": "ephemeral"}
            }]
            log(f"✅ OpenAI→Anthropic: Sonnet/Opus 无系统消息，添加默认系统提示")
        
        # 注入到最后一条用户消息
        last_user_idx = -1
        for i in range(len(converted_messages) - 1, -1, -1):
            if converted_messages[i].get("role") == "user":
                last_user_idx = i
                break
        
        if last_user_idx >= 0:
            msg = converted_messages[last_user_idx]
            content = msg.get("content", "")
            if isinstance(content, str):
                msg["content"] = [{"type": "text", "text": content, "cache_control": {"type": "ephemeral"}}]
                log(f"✅ OpenAI→Anthropic: 注入 cache_control 到 messages[{last_user_idx}] (str→list)")
            elif isinstance(content, list):
                if len(content) == 0:
                    content.append({"type": "text", "text": "", "cache_control": {"type": "ephemeral"}})
                else:
                    # 添加新块而不是修改最后一个块
                    content.append({
                        "type": "text",
                        "text": "",
                        "cache_control": {"type": "ephemeral"}
                    })
                log(f"✅ OpenAI→Anthropic: 注入 cache_control 到 messages[{last_user_idx}] ({len(content)}个块)")                
    for param in ("temperature", "top_p", "stop_sequences", "metadata", "thinking"):
        if param in data:
            anthropic_data[param] = data[param]
    
    return anthropic_data


# ═══════════════════════════════════════════════════════════════════
#  流式响应转换器
# ═══════════════════════════════════════════════════════════════════

class AnthropicStreamConverter:
    """
    Anthropic SSE 流式响应转 OpenAI 格式
    思维链：仅输出到终端，不转发到客户端
    """
    
    def __init__(self):
        self.msg_id = None
        self.model = "claude"
        self.has_thinking = False
        self.thinking_buffer = ""
        self.content_buffer = ""
        self.usage = {}
    
    def make_chunk(self, delta=None, finish_reason=None, index=0):
        delta = delta or {}
        choice = {"index": index, "delta": delta}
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
        
        lines = text.split('\n')
        event_type = ""
        data_str = ""
        
        for line in lines:
            line = line.rstrip('\r')
            
            if line.startswith('event:'):
                event_type = line[6:].strip()
            elif line.startswith('data:'):
                data_str = line[5:].strip()
            elif line == '':
                if data_str == '[DONE]':
                    yield b'data: [DONE]\n\n'
                    event_type = ""
                    data_str = ""
                    continue
                
                if not data_str:
                    continue
                
                try:
                    data = json.loads(data_str)
                except json.JSONDecodeError:
                    event_type = ""
                    data_str = ""
                    continue
                
                chunk_type = data.get("type", "")
                
                if chunk_type == "message_start":
                    msg = data.get("message", {})
                    self.msg_id = msg.get("id", f"chatcmpl-{uuid.uuid4().hex[:8]}")
                    self.model = msg.get("model", data.get("model", "claude"))
                    
                    content_blocks = msg.get("content", [])
                    for block in content_blocks:
                        if block.get("type") == "thinking":
                            self.has_thinking = True
                    
                    log(f"📥 消息开始: id={self.msg_id}, model={self.model}")
                    if self.has_thinking:
                        log(f"💭 该消息包含思维链")
                    
                    yield self.make_chunk({"role": "assistant", "content": ""})
                
                elif chunk_type == "content_block_start":
                    block = data.get("content_block", {})
                    block_type = block.get("type", "")
                    block_index = data.get("index", 0)
                    
                    if block_type == "thinking":
                        log(f"💭 [思维链块 #{block_index}] 开始")
                        self.has_thinking = True
                    elif block_type == "text":
                        log(f"📝 [文本块 #{block_index}] 开始")
                
                elif chunk_type == "content_block_delta":
                    delta = data.get("delta", {})
                    delta_type = delta.get("type", "")
                    
                    if delta_type == "thinking_delta":
                        # 思维链只输出到终端，不转发到客户端
                        thinking_text = delta.get("thinking", "")
                        if thinking_text:
                            self.thinking_buffer += thinking_text
                            # 只打印到终端，不 yield 任何内容
                            print(f"💭 {thinking_text}", end="", flush=True)
                        # ★★★ 关键修复：不生成任何 chunk 给客户端 ★★★
                    
                    elif delta_type == "text_delta":
                        text_content = delta.get("text", "")
                        if text_content:
                            self.content_buffer += text_content
                            yield self.make_chunk({"content": text_content})
                            
                elif chunk_type == "content_block_stop":
                    block_index = data.get("index", 0)
                    log(f"📄 [块 #{block_index}] 结束")
                
                elif chunk_type == "message_delta":
                    delta = data.get("delta", {})
                    stop_reason = delta.get("stop_reason", "end_turn")
                    usage = data.get("usage", {})
                    
                    self.usage = usage
                    input_tokens = usage.get("input_tokens", 0)
                    output_tokens = usage.get("output_tokens", 0)
                    cache_read = usage.get("cache_read_input_tokens", 0)
                    cache_write = usage.get("cache_creation_input_tokens", 0)
                    thinking_tokens = usage.get("thinking_tokens", 0)
                    
                    log(f"📊 流式响应结束:")
                    log(f"   ├─ 输入: {input_tokens:,} tokens")
                    log(f"   ├─ 输出: {output_tokens:,} tokens")
                    log(f"   ├─ 思维链: {thinking_tokens:,} tokens")
                    log(f"   ├─ 缓存读: {cache_read:,} tokens")
                    log(f"   ├─ 缓存写: {cache_write:,} tokens")
                    log(f"   └─ 停止原因: {stop_reason}")
                    
                    yield self.make_chunk({}, finish_reason=stop_reason)
                
                elif chunk_type == "message_stop":
                    yield b'data: [DONE]\n\n'
                
                event_type = ""
                data_str = ""

    def reset(self):
        self.msg_id = None
        self.model = "claude"
        self.has_thinking = False
        self.thinking_buffer = ""
        self.content_buffer = ""
        self.usage = {}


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
    
    skip_keys = {"host", "content-length", "content-type", "accept-encoding", "connection"}
    
    if hasattr(incoming_headers, 'items'):
        for k, v in incoming_headers.items():
            k_lower = k.lower()
            if k_lower == "authorization":
                headers["Authorization"] = v
            elif k_lower not in skip_keys and k not in headers:
                headers[k] = v
    elif isinstance(incoming_headers, dict):
        for k, v in incoming_headers.items():
            k_lower = k.lower()
            if k_lower == "authorization":
                headers["Authorization"] = v
            elif k_lower not in skip_keys and k not in headers:
                headers[k] = v
    
    if "anthropic-beta" not in headers:
        headers["anthropic-beta"] = beta_value
    
    return headers


def make_json_response(upstream_resp, user_content="", model=""):
    """处理非流式 JSON 响应"""
    try:
        body = upstream_resp.json()
        
        usage = body.get("usage", {})
        input_t, output_t, cache_r, cache_w, thinking_t = token_counter.update_from_response(usage)
        
        # 解析内容块
        content = body.get("content", [])
        thinking_blocks = []
        text_blocks = []
        
        if isinstance(content, list):
            for i, block in enumerate(content):
                block_type = block.get("type", "")
                if block_type == "thinking":
                    thinking_text = block.get("thinking", "")
                    thinking_blocks.append(block)
                    log(f"💭 [思维链块 #{i}] 长度: {len(thinking_text)} 字符")
                    log(f"💭 ─────────── 思维链内容开始 ───────────")
                    for j in range(0, len(thinking_text), 200):
                        print(f"💭 {thinking_text[j:j+200]}", flush=True)
                    log(f"💭 ─────────── 思维链内容结束 ───────────")
                elif block_type == "text":
                    text_blocks.append(block)
        
        log(f"📊 响应统计:")
        log(f"   ├─ 输入: {input_t:,} tokens")
        log(f"   ├─ 输出: {output_t:,} tokens")
        log(f"   ├─ 思维链块: {len(thinking_blocks)} 个, 共 {thinking_t:,} tokens")
        log(f"   ├─ 文本块: {len(text_blocks)} 个")
        
        if cache_w > 0:
            log(f"💾 缓存写入: {cache_w:,} tokens")
        if cache_r > 0:
            log(f"💾 缓存读取: {cache_r:,} tokens")
        
        # 保存聊天记录
        thinking_text = ""
        response_text = ""
        if isinstance(content, list):
            for block in content:
                if block.get("type") == "thinking":
                    thinking_text = block.get("thinking", "")
                elif block.get("type") == "text":
                    response_text += block.get("text", "")
        
        chat_logger.add_user_message(user_content, model=model)
        chat_logger.add_assistant_message(
            content=response_text,
            thinking=thinking_text,
            model=model,
            usage={
                "input_tokens": input_t,
                "output_tokens": output_t,
                "cache_read": cache_r,
                "cache_write": cache_w
            }
        )
        chat_logger.save_conversation()
        
        r = Response(json.dumps(body), status=upstream_resp.status_code, content_type="application/json")
        
    except Exception as e:
        log(f"⚠️ 响应解析错误: {str(e)}")
        import traceback
        log(f"详细错误: {traceback.format_exc()}")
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
    log(f"📤 发送请求: Model={data.get('model')}")
    log(f"   系统提示: {'有' if data.get('system') else '无'}")
    log(f"   消息数: {len(data.get('messages', []))}")
    
    # 打印完整的消息内容
    messages = data.get("messages", [])
    for i, msg in enumerate(messages):
        content = msg.get("content", "")
        log(f"   ─────────────────────────────")
        log(f"   消息[{i}] role={msg.get('role')}")
        
        if isinstance(content, list):
            log(f"     📦 {len(content)} 个内容块:")
            for j, block in enumerate(content):
                block_type = block.get("type", "unknown")
                if block_type == "text":
                    text = block.get("text", "")
                    log(f"       块[{j}] text: {text[:100]}{'...' if len(text) > 100 else ''}")
                elif block_type == "document":
                    source = block.get("source", {})
                    log(f"       块[{j}] document: {source.get('media_type', 'unknown')}")
                else:
                    log(f"       块[{j}] {block_type}")
        else:
            log(f"     📄 text: {content[:100]}{'...' if len(content) > 100 else ''}")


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
            
            if resp.status_code != 200:
                log(f"🔴 上游响应 status={resp.status_code}")
            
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
    log(f"   完整请求: {json.dumps(data, ensure_ascii=False)[:1000]}")
    inject_cache_control_anthropic(data)
    headers = build_anthropic_headers(request.headers)
    print_request_debug(data, headers)
    
    refresher.update(data, headers)
    
    # 提取用户消息用于日志
    user_content = ""
    messages = data.get("messages", [])
    for msg in reversed(messages):
        if msg.get("role") == "user":
            content = msg.get("content", "")
            if isinstance(content, str):
                user_content = content
            elif isinstance(content, list):
                for block in content:
                    if block.get("type") == "text":
                        user_content = block.get("text", "")
                        break
            break
    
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
        return Response(resp.content, status=resp.status_code, content_type="application/json")
    
    # 记录用户消息
    chat_logger.add_user_message(user_content, model=data.get("model", ""))
    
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
        return make_json_response(resp, user_content=user_content, model=data.get("model", ""))


@app.route("/v1/chat/completions", methods=["POST"])
def proxy_chat_completions():
    """OpenAI 兼容端点"""
    data = request.get_json(force=True)
    original_model = data.get("model", "")
    
    # 🔧 模型名称标准化
    model = normalize_model_name(original_model)
    if model != original_model:
        log(f"🔄 模型映射: {original_model} → {model}")
        data["model"] = model
    
    stream = data.get("stream", False)
    log(f"📥 收到 ChatBox 请求: {datetime.datetime.now().strftime('%H:%M:%S')}")
    log(f"🔵 [OpenAI] model={model} stream={stream}")
    log(f"   完整请求: {json.dumps(data, ensure_ascii=False)[:1000]}")

        # ═══════════════════════════════════════════════════════════════════
    #  🔧 请求去重器 - 防止 ChatBox 同时发送多个请求
    # ═══════════════════════════════════════════════════════════════════
    import time
    if not hasattr(proxy_chat_completions, "_last_request_time"):
        proxy_chat_completions._last_request_time = 0
        proxy_chat_completions._last_request_model = ""
    
    current_time = time.time()
    # 如果 0.5 秒内有相同模型的请求，忽略旧的
    if current_time - proxy_chat_completions._last_request_time < 0.5:
        if proxy_chat_completions._last_request_model == model:
            log(f"⏭️ 忽略重复请求: model={model} (0.5秒内)")
            return Response(
                json.dumps({"error": {"type": "rate_limit", "message": "Duplicate request ignored"}}),
                status=429, content_type="application/json"
            )
    
    proxy_chat_completions._last_request_time = current_time
    proxy_chat_completions._last_request_model = model
    # ═══════════════════════════════════════════════════════════════════
    
    # ═══════════════════════════════════════════════════════════════════
    #  🔧 对话历史截断器 - 防止请求过大导致503
    # ═══════════════════════════════════════════════════════════════════
    MAX_HISTORY_MESSAGES = 10  # 最大保留消息对数（user+assistant算1对）

    messages = data.get("messages", [])
    if len(messages) > 3:  # 超过1对对话时进行截断
        # 保留系统提示 + 最近的消息
        system_msgs = [m for m in messages if m.get("role") == "system"]
        non_system_msgs = [m for m in messages if m.get("role") != "system"]
        
        # 保留最近的消息（保留最后MAX_HISTORY_MESSAGES对）
        keep_count = MAX_HISTORY_MESSAGES * 2
        recent_msgs = non_system_msgs[-keep_count:] if len(non_system_msgs) > keep_count else non_system_msgs
        
        # 重新组装消息
        data["messages"] = system_msgs + recent_msgs
        
        original_count = len(messages)
        new_count = len(data["messages"])
        log(f"⚠️ 对话历史已截断: {original_count}条 → {new_count}条")
    # ═══════════════════════════════════════════════════════════════════

    anthropic_data = convert_openai_to_anthropic(data)
    anthropic_data["model"] = model
    headers = build_anthropic_headers(request.headers)
    
    refresher.update(anthropic_data, headers)
    
    # 提取用户消息用于日志
    user_content = ""
    messages = data.get("messages", [])
    for msg in reversed(messages):
        if msg.get("role") == "user":
            content = msg.get("content", "")
            if isinstance(content, str):
                user_content = content
            elif isinstance(content, list):
                for block in content:
                    if block.get("type") == "text":
                        user_content = block.get("text", "")
                        break
            break
    
    try:
        resp = make_request(
            "POST",
            f"{UPSTREAM}/v1/messages",
            headers=headers, json=anthropic_data,
            stream=stream, timeout=120
        )
        log(f"🟢 上游响应 status={resp.status_code}")
    except Exception as e:
        log(f"❌ 请求失败: {str(e)}")
        return Response(
            json.dumps({"error": {"type": "api_error", "message": str(e)}}),
            status=502, content_type="application/json"
        )
    
    if resp.status_code != 200:
        log(f"❌ 上游返回错误 {resp.status_code}: {resp.text[:500]}")
        return Response(resp.content, status=resp.status_code, content_type="application/json")

    # 记录用户消息
    chat_logger.add_user_message(user_content, model=model)
    
    if stream:
        converter = AnthropicStreamConverter()
        request_id = resp.headers.get("anthropic-rtl-request-id", f"req-{uuid.uuid4().hex[:8]}")
        log(f"🔗 请求ID: {request_id}")
        
        def generate():
            try:
                for raw in resp.iter_content(chunk_size=None):
                    for chunk in converter.parse_and_convert(raw):
                        yield chunk
            finally:
                # 保存聊天记录
                chat_logger.add_assistant_message(
                    content=converter.content_buffer,
                    thinking=converter.thinking_buffer,
                    model=model,
                    usage=converter.usage
                )
                chat_logger.save_conversation()
                log("✅ 流式响应结束，聊天记录已保存")
        
        response = make_stream_response(generate)
        response.headers["X-Request-ID"] = request_id
        return response
    else:
        return make_json_response(resp, user_content=user_content, model=model)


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
    return Response(json.dumps({"success": True, "stats": stats}), status=200, content_type="application/json")


@app.route("/stats/reset", methods=["POST"])
def reset_stats():
    token_counter.reset_session_stats()
    return Response(json.dumps({"success": True, "message": "统计已重置"}), status=200, content_type="application/json")


@app.route("/refresher/<action>", methods=["POST"])
def refresher_control(action):
    if action == "enable":
        refresher.enabled = True
        return Response(json.dumps({"success": True, "message": "缓存刷新器已启用"}), status=200)
    elif action == "disable":
        refresher.enabled = False
        return Response(json.dumps({"success": True, "message": "缓存刷新器已禁用"}), status=200)
    return Response(json.dumps({"error": "Invalid action"}), status=400)

@app.route("/v1/models", methods=["GET"])
def list_models():
    """返回模型列表（修复ChatBox兼容性问题）"""
    models = [
        {"id": "claude-opus-4-6", "object": "model", "created": 1731382400, "owned_by": "anthropic"},
        {"id": "claude-sonnet-4-6", "object": "model", "created": 1731382400, "owned_by": "anthropic"},
        {"id": "claude-haiku-4-5-20251001", "object": "model", "created": 1731382400, "owned_by": "anthropic"},
        {"id": "claude-3-5-sonnet-20241022", "object": "model", "created": 1731382400, "owned_by": "anthropic"},
        {"id": "claude-3-sonnet-20240229", "object": "model", "created": 1731382400, "owned_by": "anthropic"},
        {"id": "claude-3-haiku-20240229", "object": "model", "created": 1731382400, "owned_by": "anthropic"},
    ]
    
    # ChatBox 要求的格式：data 包含 models 数组
    return Response(
        json.dumps({
            "object": "list",
            "data": {
                "models": models
            }
        }),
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
            r = Response(json.dumps({"error": {"type": "api_error", "message": str(e)}}),
                         status=502, content_type="application/json")
    
    r.headers["Access-Control-Allow-Origin"] = "*"
    r.headers["Access-Control-Allow-Headers"] = "*"
    r.headers["Access-Control-Allow-Methods"] = "*"
    r.headers["Access-Control-Allow-Methods"] = "*"
    return r


if __name__ == "__main__":
    print("=" * 60, flush=True)
    print("  🤖 智能缓存代理 v17 (CherryStudio文件格式修复)", flush=True)
    print("=" * 60, flush=True)
    print("  📌 功能说明:", flush=True)
    print("  • 自动识别 CherryStudio 的文件格式", flush=True)
    print("  • 将 'filename.txt\\ncontent' 转换为 document 格式", flush=True)
    print("  • 缓存注入到最后一个内容块", flush=True)
    print("  • 思维链仅输出到终端（不转发到客户端）", flush=True)
    print("", flush=True)
    print("  📡 HTTP 地址: http://localhost:8080", flush=True)
    print("  📊 统计接口: GET /stats", flush=True)
    print("=" * 60, flush=True)
    app.run(host="0.0.0.0", port=8080, debug=False, threaded=True)
