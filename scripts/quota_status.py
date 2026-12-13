#!/usr/bin/env python3
"""Read Codex, Gemini, DeepSeek, Grok, and TAG quota on demand."""

import argparse
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import select
import shlex
import shutil
import subprocess
import tempfile
import time
from urllib import request, error
from urllib.parse import parse_qs, urlsplit


STATE = Path.home() / ".local/state/botmux-quota/snapshots.json"
TAG_STATE = STATE.with_name("tag-latest.json")
KEY_FILE = Path.home() / ".config/botmux-quota/deepseek-api-key"
OPENCLASH_SSH_HOST = os.environ.get("OPENCLASH_SSH_HOST")

# Optional image keys uploaded by the sending Feishu application.
PORTRAITS = {
    "ChatGPT": (os.environ.get("FEISHU_CODEX_IMAGE_KEY"), "116px 112px"),
    "Gemini": (os.environ.get("FEISHU_GEMINI_IMAGE_KEY"), "116px 100px"),
    "Grok": (os.environ.get("FEISHU_GROK_IMAGE_KEY"), "100px 100px"),
    "DeepSeek": (os.environ.get("FEISHU_DEEPSEEK_IMAGE_KEY"), "100px 96px"),
}


def codex_subscription_expiry(account_id, timeout=8):
    """Read live subscription expiry for the same account as the quota response."""
    if not account_id:
        return None
    auth_path = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "auth.json"
    try:
        tokens = json.loads(auth_path.read_text())["tokens"]
        if tokens["account_id"] != account_id:
            return None
        url = "https://chatgpt.com/backend-api/accounts/check/v4-2023-04-27"
        req = request.Request(url, headers={"Accept": "application/json", "User-Agent": "codex-cli"})
        req.add_unredirected_header("Authorization", "Bearer " + tokens["access_token"])
        req.add_unredirected_header("ChatGPT-Account-Id", account_id)
        with request.urlopen(req, timeout=timeout) as response:
            if response.geturl() != url:
                return None
            entitlement = json.load(response)["accounts"][account_id]["entitlement"]
        if entitlement["has_active_subscription"] is True:
            expiry = dt.datetime.fromisoformat(entitlement["expires_at"].replace("Z", "+00:00"))
            if expiry.tzinfo is not None:
                return expiry.timestamp()
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return None


def codex_rate_limits(timeout=20, *, include_expiry=True):
    proc = subprocess.Popen(
        [os.environ.get("CODEX_BIN", "codex"), "app-server"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, bufsize=1,
    )
    def send(message):
        proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()
    def receive(message_id):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            ready, _, _ = select.select([proc.stdout], [], [], max(0, deadline - time.monotonic()))
            if not ready:
                break
            line = proc.stdout.readline()
            if not line:
                break
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            if message.get("id") == message_id:
                if "error" in message:
                    raise RuntimeError("Codex app-server 额度请求失败")
                return message.get("result") or {}
        raise TimeoutError("Codex app-server did not respond")
    try:
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "clientInfo": {"name": "botmux-quota", "title": "BotMux Quota", "version": "1.0.0"},
            "capabilities": {"experimentalApi": True},
        }})
        receive(1)
        send({"jsonrpc": "2.0", "method": "initialized"})
        send({"jsonrpc": "2.0", "id": 2, "method": "account/rateLimits/read", "params": None})
        result = receive(2)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    limits = (result.get("rateLimitsByLimitId") or {}).get("codex") or result.get("rateLimits") or {}
    windows = []
    for window in (limits.get("primary"), limits.get("secondary")):
        if isinstance(window, dict) and isinstance(window.get("usedPercent"), (int, float)):
            minutes = window.get("windowDurationMins")
            windows.append({
                "minutes": minutes,
                "remaining": max(0, min(100, 100 - float(window["usedPercent"]))),
                "resets_at": window.get("resetsAt"),
            })
    if not windows:
        raise RuntimeError("Codex did not return a usable subscription window")
    # Account-level count from the Codex app-server account/rateLimits/read response.
    reset_credits = result.get("rateLimitResetCredits")
    if not isinstance(reset_credits, dict):
        reset_credits = {}
    reset_count = reset_credits.get("availableCount")
    if type(reset_count) is not int or reset_count < 0:
        reset_count = None
    checked_at = time.time()
    reset_expiry = min(
        (credit["expiresAt"] for credit in reset_credits.get("credits") or []
         if credit.get("status") == "available" and type(credit.get("expiresAt")) is int
         and credit["expiresAt"] > checked_at),
        default=None,
    )
    return {
        "plan": limits.get("planType"),
        "windows": windows,
        "reset_count": reset_count,
        "reset_expires_at": reset_expiry,
        "subscription_expires_at": codex_subscription_expiry(result.get("accountId")) if include_expiry else None,
    }


def deepseek_balance(timeout=15):
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    key_file = os.environ.get("DEEPSEEK_API_KEY_FILE") or str(KEY_FILE)
    if not key and Path(key_file).expanduser().exists():
        key = Path(key_file).expanduser().read_text().strip()
    if not key:
        raise RuntimeError("未配置 DEEPSEEK_API_KEY（需要 DeepSeek 开放平台 API Key）")
    req = request.Request("https://api.deepseek.com/user/balance", headers={
        "Accept": "application/json",
    })
    req.add_unredirected_header("Authorization", "Bearer " + key)
    try:
        with request.urlopen(req, timeout=timeout) as response:
            data = json.load(response)
    except error.HTTPError as exc:
        raise RuntimeError(f"DeepSeek 余额接口返回 HTTP {exc.code}") from None
    balances = data.get("balance_infos")
    if not isinstance(balances, list):
        raise RuntimeError("DeepSeek 余额响应缺少 balance_infos")
    return {"available": data.get("is_available"), "balances": [
        {"currency": item["currency"], "total": item["total_balance"]}
        for item in balances if "currency" in item and "total_balance" in item
    ]}


def grok_quota(timeout=15):
    proc = subprocess.Popen(
        [os.environ.get("GROK_BIN", "grok"), "agent", "stdio"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, bufsize=1,
    )
    def send(message):
        proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()
    def receive(message_id):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            ready, _, _ = select.select([proc.stdout], [], [], max(0, deadline - time.monotonic()))
            if not ready:
                break
            line = proc.stdout.readline()
            if not line:
                break
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            if message.get("id") == message_id:
                if "error" in message:
                    raise RuntimeError("Grok CLI 额度请求失败")
                return message.get("result") or {}
        raise TimeoutError("Grok agent did not respond")
    try:
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "1", "clientCapabilities": {
                "fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False,
            },
        }})
        receive(1)
        send({"jsonrpc": "2.0", "id": 2, "method": "_x.ai/billing", "params": {}})
        result = receive(2)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    config = result.get("config") or {}
    used = config.get("creditUsagePercent")
    if isinstance(used, bool) or not isinstance(used, (int, float)) or not 0 <= used <= 100:
        raise RuntimeError("Grok 未返回可用的订阅额度百分比")
    period = config.get("currentPeriod") or {}
    return {
        "plan": result.get("subscription_tier"),
        "remaining": 100 - float(used),
        "resets_at": period.get("end") or config.get("billingPeriodEnd"),
        "period": period.get("type"),
    }


def parse_gemini_usage(payload):
    """Select Gemini model quota buckets from Antigravity's native usage output."""
    groups = ((payload.get("command") or {}).get("data") or {}).get("groups")
    if not isinstance(groups, list):
        raise RuntimeError("Antigravity CLI 未返回额度分组")
    windows = []
    for group in groups:
        if not isinstance(group, dict):
            continue
        buckets = group.get("buckets")
        if not isinstance(buckets, list):
            continue
        for bucket in buckets:
            if not isinstance(bucket, dict):
                continue
            bucket_id = bucket.get("id")
            if not isinstance(bucket_id, str) or not bucket_id.startswith("gemini-"):
                continue
            fraction = bucket.get("remaining_fraction")
            if isinstance(fraction, bool) or not isinstance(fraction, (int, float)) or not 0 <= fraction <= 1:
                continue
            window = str(bucket.get("window") or "").lower()
            if window in ("5h", "5-hour", "five-hour") or "5h" in bucket_id:
                label = "5 小时额度"
            elif window == "weekly" or "weekly" in bucket_id:
                label = "每周额度"
            else:
                label = bucket.get("name") or bucket_id
            windows.append({
                "id": bucket_id,
                "name": label,
                "window": window,
                "remaining": round(100 * fraction, 2),
                "remaining_fraction": fraction,
                "resets_at": bucket.get("reset_time"),
            })
    if not windows:
        raise RuntimeError("Antigravity CLI 未返回可用的 Gemini 模型额度")
    return {"source": "Antigravity CLI", "windows": windows}


def gemini_quota(timeout=20):
    """Query Google AI subscription model limits without making a model call."""
    binary = os.environ.get("ANTIGRAVITY_BIN") or shutil.which("agy") or str(Path.home() / ".local/bin/agy")
    try:
        proc = subprocess.run(
            [binary, "usage", "--json"],
            capture_output=True, text=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError("Antigravity CLI 额度查询超时") from None
    if proc.returncode:
        if "sign in" in proc.stderr.lower() or "sign in" in proc.stdout.lower():
            raise RuntimeError("请先在本机登录 Antigravity CLI")
        if "not currently available in your location" in (proc.stderr + proc.stdout).lower():
            raise RuntimeError("当前 Google 账号所在地区暂不支持 Antigravity")
        raise RuntimeError("Antigravity CLI 额度查询失败")
    try:
        return parse_gemini_usage(json.loads(proc.stdout))
    except json.JSONDecodeError:
        raise RuntimeError("Antigravity CLI 未返回有效 JSON") from None


def tag_quota(timeout=30):
    """Read the active OpenClash TAG account's usage from the user-center API."""
    if not OPENCLASH_SSH_HOST:
        raise RuntimeError("未配置 OPENCLASH_SSH_HOST")
    try:
        result = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
             "--", OPENCLASH_SSH_HOST, "uci -q show openclash"],
            capture_output=True, text=True, timeout=10,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError("读取路由器 OpenClash 配置超时") from None
    if result.returncode:
        raise RuntimeError("无法通过 SSH 读取路由器 OpenClash 配置")
    sections = {}
    for line in result.stdout.splitlines():
        if "=" not in line or not line.startswith("openclash."):
            continue
        key, raw = line.split("=", 1)
        try:
            value = shlex.split(raw)
        except ValueError:
            continue
        if len(value) != 1:
            continue
        value = value[0]
        if "." in key[len("openclash."):]:
            section, option = key.rsplit(".", 1)
            sections.setdefault(section, {}).setdefault(option, []).append(value)
        else:
            sections.setdefault(key, {})["_type"] = value
    active_path = (sections.get("openclash.config", {}).get("config_path") or [""])[0]
    active_name = Path(active_path).stem
    candidates = []
    for section in sections.values():
        if section.get("_type") not in ("config_subscribe", "subscribe_info"):
            continue
        name = (section.get("name") or [""])[0]
        if name.lower() not in (active_name.lower(), "tag"):
            continue
        if (section.get("enabled") or ["1"])[0] == "0":
            continue
        candidates.extend(section.get("url") or section.get("address") or [])
    candidates = [item.strip() for value in candidates for item in value.splitlines()
                  if item.strip().startswith("https://")]
    if len(candidates) != 1:
        raise RuntimeError("路由器未配置唯一的 TAG 订阅信息 URL，无法读取服务商额度")
    # The keepalive and the quota card share the same Chrome tab and page script.
    STATE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (STATE.parent / "tag-query.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return tag_account_quota(candidates[0], timeout=timeout)


def tag_browser_js(javascript, timeout=15):
    """Run a small script in the signed-in TAG tab without exporting its token.

    Multiple Chrome processes share the same app name and bundle ID here. Address
    the user's process by PID so Apple Events do not select a headless clone.
    """
    process_list = subprocess.run(["ps", "-axo", "pid=,comm="], capture_output=True,
                                  text=True, timeout=5)
    if process_list.returncode:
        raise RuntimeError("无法查找本机 Chrome 进程")
    primary, others = [], []
    for line in process_list.stdout.splitlines():
        pid, _, command = line.strip().partition(" ")
        if not pid.isdigit() or not command.endswith("/Contents/MacOS/Google Chrome"):
            continue
        details = subprocess.run(["ps", "-p", pid, "-o", "command="],
                                 capture_output=True, text=True, timeout=5)
        (others if "--user-data-dir=" in details.stdout else primary).append(pid)
    pids = primary + others
    if not pids:
        raise RuntimeError("TAG 用户中心浏览器未打开")
    # Apple ScriptingBridge supports applicationWithProcessIdentifier. Only the
    # requested page script's result returns to Python; its auth token stays in Chrome.
    bridge = r'''ObjC.import('ScriptingBridge');
ObjC.import('Foundation');
function run(argv) {
  const js = ObjC.unwrap($.NSString.stringWithContentsOfFileEncodingError(
    $(argv[0]), $.NSUTF8StringEncoding, null));
  let found = false;
  for (let k = 1; k < argv.length; k++) {
    const app = $.SBApplication.applicationWithProcessIdentifier(Number(argv[k]));
    if (!app || app.isNil()) continue;
    const windows = app.valueForKey('windows');
    for (let i = 0; i < windows.count; i++) {
      const tabs = windows.objectAtIndex(i).valueForKey('tabs');
      for (let j = 0; j < tabs.count; j++) {
        const tab = tabs.objectAtIndex(j);
        const url = ObjC.unwrap(tab.valueForKey('URL')) || '';
        if (!url.startsWith('https://user.tagss14.pro/')) continue;
        found = true;
        try {
          const value = tab.performSelectorWithObject('executeJavascript:', $(js));
          if (value && !value.isNil())
            return String(ObjC.unwrap(value.description ? value.description : value));
        } catch (e) { }
      }
    }
  }
  return found ? 'js_error' : 'missing';
}'''
    try:
        with tempfile.TemporaryDirectory(prefix="botmux-tag-") as directory:
            runner = Path(directory) / "bridge.js"
            page_script = Path(directory) / "page.js"
            runner.write_text(bridge, encoding="utf-8")
            page_script.write_text(javascript, encoding="utf-8")
            result = subprocess.run(["osascript", "-l", "JavaScript", str(runner),
                                     str(page_script), *pids], capture_output=True,
                                    text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError("TAG 用户中心浏览器响应超时") from None
    if result.returncode:
        raise RuntimeError("无法读取 TAG 用户中心标签页")
    if result.stdout.strip() == "js_error":
        raise RuntimeError("TAG 用户中心页面脚本读取失败")
    return result.stdout.strip()


def tag_account_quota(router_url, timeout=30):
    """Read the signed-in account API asynchronously, without the subscription endpoint."""
    if subprocess.run(["pgrep", "-x", "Google Chrome"], capture_output=True).returncode:
        raise RuntimeError("TAG 用户中心浏览器未打开")
    state = tag_browser_js("JSON.stringify({origin:location.origin,token:!!localStorage.getItem('tag:token')})")
    if state == "missing":
        raise RuntimeError("请在 Chrome 打开并登录 TAG 用户中心")
    try:
        page = json.loads(state)
    except json.JSONDecodeError:
        raise RuntimeError("TAG 用户中心页面未就绪") from None
    if page.get("origin") != "https://user.tagss14.pro":
        raise RuntimeError("TAG 用户中心页面来源不符")
    if not page.get("token"):
        raise RuntimeError("TAG 用户中心登录态不可用，请在 Chrome 自行登录")
    javascript = """(()=>{
      window.__botmuxTagQuota={state:'waiting'};
      const controller=new AbortController();
      const timer=setTimeout(()=>controller.abort(),12000);
      fetch('/api/v1/user/getSubscribe',{
        headers:{Authorization:localStorage.getItem('tag:token')||''},
        credentials:'same-origin',redirect:'error',signal:controller.signal
      }).then(async response=>{
        const body=await response.text();
        clearTimeout(timer);
        if(response.status!==200){
          window.__botmuxTagQuota={state:'done',status:response.status,
            challenge:response.status===403&&(response.headers.get('content-type')||'').includes('text/html')};
          return;
        }
        try{
          const data=JSON.parse(body).data||{};
          window.__botmuxTagQuota={state:'done',status:200,u:data.u,d:data.d,
            transfer_enable:data.transfer_enable,expired_at:data.expired_at,
            reset_day:data.reset_day,subscribe_url:data.subscribe_url};
        }catch(e){window.__botmuxTagQuota={state:'error',reason:'invalid_json'}}
      }).catch(e=>{
        clearTimeout(timer);
        window.__botmuxTagQuota={state:'error',reason:e.name};
      });
      return 'started';
    })()"""
    if tag_browser_js(javascript) != "started":
        raise RuntimeError("TAG 用户中心接口请求未启动")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(0.5)
        raw = tag_browser_js("JSON.stringify(window.__botmuxTagQuota||{state:'missing'})")
        if raw == "missing":
            raise RuntimeError("TAG 用户中心页面已跳转，请在 Chrome 重新登录")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            raise RuntimeError("TAG 用户中心页面未返回有效状态") from None
        if payload.get("state") == "done":
            break
        if payload.get("state") == "error":
            raise RuntimeError("TAG 用户中心接口请求失败或超时")
    else:
        raise RuntimeError("TAG 用户中心接口请求超时")
    if payload.get("challenge"):
        raise RuntimeError("TAG 用户中心需要在 Chrome 标签页完成页面验证")
    if payload.get("status") != 200:
        if payload.get("status") in (401, 403) or payload.get("error") == "login":
            raise RuntimeError("TAG 用户中心登录态不可用")
        raise RuntimeError("TAG 用户中心接口暂不可用")
    browser_token = parse_qs(urlsplit(payload.get("subscribe_url") or "").query).get("token", [])
    router_token = parse_qs(urlsplit(router_url).query).get("token", [])
    if not browser_token or not router_token or browser_token[0] != router_token[0]:
        raise RuntimeError("TAG 用户中心账号与路由器订阅不一致")
    fields = {key: payload.get(key) for key in ("u", "d", "transfer_enable")}
    if any(type(value) is not int or value < 0 for value in fields.values()) or fields["transfer_enable"] <= 0:
        raise RuntimeError("TAG 用户中心未返回有效的流量数据")
    used = fields["u"] + fields["d"]
    total = fields["transfer_enable"]
    reset_day = payload.get("reset_day")
    return {"name": "TAG", "remaining_bytes": max(0, total - used),
            "total_bytes": total, "used_bytes": used,
            "remaining_percent": max(0, 100 * (total - used) / total),
            "expires_at": payload.get("expired_at"),
            "reset_day": reset_day if type(reset_day) is int and reset_day >= 0 else None,
            "source": "TAG 用户中心"}


def gib(value):
    if value < 1024:
        return f"{value} B"
    if value < 1024 ** 2:
        return f"{value / 1024:.2f} KiB"
    if value < 10 * 1024 ** 2:
        return f"{value / 1024 ** 2:.2f} MiB"
    return f"{value / 1024 ** 3:.2f} GiB"


def traffic_delta(current, old):
    difference = old - current
    if difference > 0:
        return f"较上次减少 {gib(difference)}"
    if difference < 0:
        return f"较上次增加 {gib(-difference)}"
    return "较上次无变化"


def tag_reset_note(tag):
    days = tag.get("reset_day")
    if type(days) is not int:
        return ""
    return "即将重置流量" if days == 0 else f"约 {days} 天后重置流量"


def window_name(minutes):
    return {300: "5 小时", 10080: "7 天", 1440: "24 小时", 43200: "30 天"}.get(minutes, f"{minutes} 分钟")


def local_time(timestamp, with_year=False):
    if not timestamp:
        return "未知"
    if isinstance(timestamp, str):
        timestamp = dt.datetime.fromisoformat(timestamp.replace("Z", "+00:00")).timestamp()
    pattern = "%Y-%m-%d %H:%M" if with_year else "%m-%d %H:%M"
    return dt.datetime.fromtimestamp(timestamp).astimezone().strftime(pattern)


def reset_time(timestamp, now=None, *, compact=False):
    label = "重置" if compact else f"重置 {local_time(timestamp)}"
    if not timestamp:
        return "重置（未知）" if compact else label
    if isinstance(timestamp, str):
        timestamp = dt.datetime.fromisoformat(timestamp.replace("Z", "+00:00")).timestamp()
    remaining = float(timestamp) - (time.time() if now is None else now)
    if remaining <= 0:
        return "已到重置时间" if compact else f"{label}（已到重置时间）"
    hours = int(remaining // 3600)
    if hours == 0:
        duration = "不足 1 小时"
    else:
        days, hours = divmod(hours, 24)
        duration = f"{days} 天 {hours} 小时" if days else f"{hours} 小时"
    return f"重置（{duration}）" if compact else f"{label}（还剩 {duration}）"


def codex_window_reset(old, new):
    """Avoid treating small changes to a rolling reset timestamp as a reset."""
    if not old or not old.get("resets_at") or not new.get("resets_at"):
        return False
    return (new["remaining"] - old["remaining"] >= 20
            and new["remaining"] >= 90
            and new["resets_at"] - old["resets_at"] >= 3600)


def gemini_window_reset(old, new):
    return bool(old and new["remaining"] - old["remaining"] >= 20
                and new["remaining"] >= 90)


def read_state(path):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def write_state(path, state):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".snapshots-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as file:
            json.dump(state, file, ensure_ascii=False, indent=2)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def codex_details(codex):
    subscription = codex.get("subscription_expires_at")
    reset_count = codex.get("reset_count")
    reset_expiry = codex.get("reset_expires_at")
    subscription_text = local_time(subscription, True) if subscription else "暂不可读"
    reset_count_text = f"{reset_count} 张" if reset_count is not None else "暂不可读"
    reset_line = f"可用重置卡 {reset_count_text}"
    if reset_count != 0:
        reset_expiry_text = local_time(reset_expiry, True) if reset_expiry else "暂不可读"
        reset_line += f" · 最近到期 {reset_expiry_text}"
    return (
        reset_line,
        f"订阅到期 {subscription_text}",
    )


def render(codex, gemini, deepseek, grok, tag, previous):
    lines = ["**额度查询**", ""]
    if isinstance(codex, str):
        lines.append(f"Codex：查询失败（{codex}）")
    else:
        lines.append(f"Codex 订阅（{codex.get('plan') or '未知套餐'}）：")
        old_windows = {w["minutes"]: w for w in (previous.get("codex") or {}).get("windows", [])}
        for window in codex["windows"]:
            remaining = window["remaining"]
            old = old_windows.get(window["minutes"])
            if not old:
                change = "首次记录"
            elif codex_window_reset(old, window):
                change = "额度窗口已重置"
            else:
                diff = old["remaining"] - remaining
                change = f"较上次减少 {diff:g} 个百分点" if diff >= 0 else f"较上次增加 {-diff:g} 个百分点"
            lines.append(f"- {window_name(window['minutes'])}剩余 {remaining:g}%；{change}；{reset_time(window['resets_at'])}")
        lines.extend(f"- {detail}" for detail in codex_details(codex))
    lines.append("")
    if isinstance(gemini, str):
        lines.append(f"Gemini 模型额度：查询失败（{gemini}）")
    else:
        lines.append("Gemini 模型额度（Antigravity CLI）：")
        old_windows = {w["id"]: w for w in (previous.get("gemini") or {}).get("windows", [])}
        for window in gemini["windows"]:
            old = old_windows.get(window["id"])
            delta = change_text(window["remaining"], old["remaining"] if old else None,
                                gemini_window_reset(old, window))
            lines.append(f"- {window['name']}：剩余 {window['remaining']:g}%；{delta}；{reset_time(window['resets_at'])}")
    lines.append("")
    if isinstance(deepseek, str):
        lines.append(f"DeepSeek API：{deepseek}")
    else:
        lines.append("DeepSeek API 余额：")
        old_balances = {b["currency"]: b for b in (previous.get("deepseek") or {}).get("balances", [])}
        from decimal import Decimal
        for balance in deepseek["balances"]:
            amount = Decimal(balance["total"])
            old = old_balances.get(balance["currency"])
            if not old:
                change = "首次记录"
            else:
                diff = Decimal(old["total"]) - amount
                change = f"较上次减少 {diff:.2f}" if diff >= 0 else f"较上次增加 {-diff:.2f}"
            lines.append(f"- {balance['currency']} {amount:.2f}；{change}")
        if not deepseek["balances"]:
            lines.append("- 接口未返回余额")
    lines.append("")
    if isinstance(grok, str):
        lines.append(f"Grok：查询失败（{grok}）")
    else:
        old = previous.get("grok")
        if not old:
            change = "首次记录"
        elif old.get("resets_at") != grok.get("resets_at"):
            change = "额度窗口已重置"
        else:
            diff = old["remaining"] - grok["remaining"]
            change = f"较上次减少 {diff:g} 个百分点" if diff >= 0 else f"较上次增加 {-diff:g} 个百分点"
        period = "周额度" if grok.get("period") == "USAGE_PERIOD_TYPE_WEEKLY" else "订阅额度"
        lines.append(f"Grok {period}（{grok.get('plan') or '未知套餐'}）：剩余 {grok['remaining']:g}%；{change}；{reset_time(grok['resets_at'])}")
    lines.append("")
    if isinstance(tag, str):
        lines.append(f"TAG 代理：查询失败（{tag}）")
    else:
        old = previous.get("tag")
        if not old:
            delta = "首次记录"
        elif old.get("total_bytes") != tag["total_bytes"]:
            delta = "套餐额度已变化"
        else:
            delta = traffic_delta(tag["remaining_bytes"], old["remaining_bytes"])
        reset = tag_reset_note(tag)
        lines.append(f"TAG 代理流量：剩余 {gib(tag['remaining_bytes'])} / {gib(tag['total_bytes'])}"
                     f"（{tag['remaining_percent']:.1f}%）；{delta}；到期 {local_time(tag['expires_at'], True)}"
                     + (f"；{reset}" if reset else ""))
    lines += ["", f"查询时间：{dt.datetime.now().astimezone():%Y-%m-%d %H:%M %Z}"]
    return "\n".join(lines)


def change_text(current, old, reset_changed=False, unit="个百分点"):
    if old is None:
        return "首次记录"
    if reset_changed:
        return "额度窗口已重置"
    difference = old - current
    if difference > 0:
        return f"较上次减少 {difference:g} {unit}"
    if difference < 0:
        return f"较上次增加 {-difference:g} {unit}"
    return "较上次无变化"


def card_percentage_change(current, old, reset_changed=False):
    if old is None or reset_changed:
        return change_text(current, old, reset_changed)
    difference = current - old
    value = f"{difference:+g}%" if difference else "0%"
    return f"<font color='green'>{value}</font>"


def card_block(label, value, change, detail, note, background, accent, primary=False, *,
               extra_rows=(), row_labels=(), footer=(), inline_note=False, portrait=None):
    elements = [
        {"tag": "markdown", "content": f"**<font color='{accent}'>{label}</font>**",
         "text_size": "normal"},
    ]
    for row_index, (value, change, detail, note) in enumerate(((value, change, detail, note), *extra_rows)):
        detail_line = detail or ""
        if note:
            detail_line += (" · " if detail_line else "") + f"<font color='grey-600'>{note}</font>"
        if inline_note and detail_line:
            change = " · ".join(filter(None, (change, detail_line)))
            detail_line = ""
        value_text = f"**<font color='{accent}'>{value}</font>**"
        text_size = "heading-2" if primary and row_index == 0 else "heading-3"
        value_row = {
            "tag": "column_set", "flex_mode": "none", "horizontal_spacing": "8px",
            "columns": [
                {"tag": "column", "width": "auto", "vertical_align": "bottom", "elements": [
                {"tag": "markdown", "content": value_text, "text_size": text_size},
                ]},
            ],
        }
        if row_labels:
            value_row["columns"][0]["elements"][0]["text_size"] = "heading-4"
            value_row["columns"].insert(0, {
                "tag": "column", "width": "auto", "vertical_align": "bottom", "elements": [
                    {"tag": "markdown", "content": row_labels[row_index], "text_size": "normal"},
                ],
            })
        if change:
            value_row["columns"].append({
                "tag": "column", "width": "weighted", "weight": 1,
                "vertical_align": "bottom", "elements": [
                    {"tag": "markdown", "content": change, "text_size": "notation"},
                ],
            })
        elements.append(value_row)
        if detail_line:
            elements.append({"tag": "markdown", "content": detail_line,
                             "text_size": "notation"})
    elements.extend({"tag": "markdown", "content": line, "text_size": "normal"} for line in footer)
    columns = [{
        "tag": "column", "width": "weighted", "weight": 1,
        "background_style": background,
        "padding": "12px", "vertical_spacing": "4px",
        "elements": elements,
    }]
    image_key, image_size = PORTRAITS.get(portrait, (None, None))
    if image_key:
        columns.append({
            "tag": "column", "width": "auto", "vertical_align": "bottom",
            "elements": [{
                "tag": "img", "img_key": image_key,
                "alt": {"tag": "plain_text", "content": f"{portrait} 形象"},
                "scale_type": "crop_center", "size": image_size, "transparent": True,
            }],
        })
    return {"tag": "column_set", "flex_mode": "none", "background_style": background,
            "columns": columns}


def build_card(codex, gemini, deepseek, grok, tag, previous):
    blocks = []
    if isinstance(codex, str):
        blocks.append(card_block("Codex 订阅", "查询失败", None, "当前无法读取", codex,
                                 "blue-50", "red-700", True, portrait="ChatGPT"))
    else:
        main = min(codex["windows"], key=lambda item: item["remaining"])
        old = next((w for w in (previous.get("codex") or {}).get("windows", [])
                    if w["minutes"] == main["minutes"]), None)
        delta = card_percentage_change(main["remaining"], old["remaining"] if old else None,
                                       codex_window_reset(old, main))
        blocks.append(card_block(
            f"Codex · {codex.get('plan') or '订阅'}", f"{main['remaining']:g}%",
            delta, None, reset_time(main["resets_at"], compact=True), "blue-50", "blue-700", True,
            footer=codex_details(codex), inline_note=True, portrait="ChatGPT",
        ))
    if isinstance(gemini, str):
        blocks.append(card_block("Gemini 模型额度", "查询失败", None, "Antigravity CLI 暂不可读", gemini,
                                 "cus-gemini-ochre", "red-700", portrait="Gemini"))
    else:
        order = {"5 小时额度": 0, "每周额度": 1}
        old_windows = {w["id"]: w for w in (previous.get("gemini") or {}).get("windows", [])}
        rows = []
        windows = sorted(gemini["windows"], key=lambda w: order.get(w["name"], 2))
        for window in windows:
            old = old_windows.get(window["id"])
            delta = card_percentage_change(window["remaining"], old["remaining"] if old else None,
                                           gemini_window_reset(old, window))
            rows.append((f"{window['remaining']:g}%", delta, None,
                         reset_time(window["resets_at"], compact=True)))
        blocks.append(card_block(
            "Gemini · Antigravity", *rows[0], "cus-gemini-ochre", "yellow-900",
            extra_rows=rows[1:], row_labels=[window["name"] for window in windows],
            inline_note=True, portrait="Gemini",
        ))
    if isinstance(grok, str):
        blocks.append(card_block("Grok 订阅", "查询失败", None, "当前无法读取", grok,
                                 "violet-50", "red-700", portrait="Grok"))
    else:
        old = previous.get("grok")
        delta = card_percentage_change(grok["remaining"], old["remaining"] if old else None,
                                       bool(old and old.get("resets_at") != grok.get("resets_at")))
        period = "周额度" if grok.get("period") == "USAGE_PERIOD_TYPE_WEEKLY" else "订阅额度"
        blocks.append(card_block(
            f"Grok · {grok.get('plan') or '订阅'}", f"{grok['remaining']:g}%",
            delta, f"{period}剩余", reset_time(grok['resets_at']),
            "violet-50", "violet-700", portrait="Grok",
        ))
    if isinstance(deepseek, str):
        blocks.append(card_block("DeepSeek API", "查询失败", None, "余额暂不可读", deepseek,
                                 "purple-50", "red-700", portrait="DeepSeek"))
    else:
        from decimal import Decimal
        if deepseek["balances"]:
            balance = next((b for b in deepseek["balances"] if b["currency"] == "CNY"),
                           deepseek["balances"][0])
            old = next((b for b in (previous.get("deepseek") or {}).get("balances", [])
                        if b["currency"] == balance["currency"]), None)
            current = Decimal(balance["total"])
            delta = change_text(current, Decimal(old["total"]) if old else None, unit=balance["currency"])
            blocks.append(card_block("DeepSeek API 余额", f"{balance['currency']} {current:.2f}",
                                     delta, None, "包含赠送余额与充值余额",
                                     "purple-50", "purple-700", portrait="DeepSeek"))
        else:
            blocks.append(card_block("DeepSeek API", "无数据", None, "接口未返回余额", "",
                                     "purple-50", "red-700", portrait="DeepSeek"))
    tag_label = "TAG 代理流量"
    if isinstance(tag, str):
        blocks.append(card_block(tag_label, "查询失败", None, "实时余额暂不可读", tag,
                                 "grey-50", "red-700"))
    else:
        old = previous.get("tag")
        delta = "首次记录" if not old else (
            "套餐额度已变化" if old.get("total_bytes") != tag["total_bytes"] else
            traffic_delta(tag["remaining_bytes"], old["remaining_bytes"]))
        reset = tag_reset_note(tag)
        note = f"总额 {gib(tag['total_bytes'])} · 到期 {local_time(tag['expires_at'], True)}"
        if reset:
            note += f" · {reset}"
        if tag.get("source"):
            note += f" · {tag['source']}"
        blocks.append(card_block(
            tag_label, gib(tag["remaining_bytes"]),
            delta, f"剩余 {tag['remaining_percent']:.1f}%",
            note,
            "grey-50", "blue-700",
        ))
    checked = dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    return {
        "schema": "2.0",
        "config": {
            "update_multi": True, "width_mode": "default",
            "summary": {"content": "Codex、Gemini、Grok、DeepSeek 与 TAG 额度速览"},
            "style": {"color": {
                "cus-gemini-ochre": {
                    "light_mode": "rgba(242,229,193,1)",
                    "dark_mode": "rgba(66,52,27,1)",
                },
            }},
        },
        "header": {
            "template": "blue",
            "title": {"tag": "plain_text", "content": "AI 额度速览"},
            "subtitle": {"tag": "plain_text", "content": f"实时查询 · {checked}"},
            "icon": {"tag": "standard_icon", "token": "ai-common_colorful"},
        },
        "body": {"direction": "vertical", "padding": "12px 12px 20px 12px",
                 "vertical_spacing": "2px", "elements": blocks},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--actor", default="local", help="比较记录的用户标识")
    parser.add_argument("--state", type=Path)
    parser.add_argument("--json", action="store_true", help="输出结构化结果")
    parser.add_argument("--card", action="store_true", help="输出飞书 Card 2.0 JSON")
    parser.add_argument("--no-save", action="store_true", help="预览，不更新上次查询记录")
    parser.add_argument("--tag-only", action="store_true", help="仅查询 TAG 用户中心并输出 JSON")
    args = parser.parse_args()
    if args.tag_only:
        try:
            result = {"status": "ok", "tag": tag_quota()}
        except RuntimeError as exc:
            result = {"status": "error", "error": str(exc)}
        except subprocess.TimeoutExpired:
            result = {"status": "error", "error": "检查本机 Chrome 进程超时"}
        except OSError as exc:
            result = {"status": "error", "error": f"TAG 查询遇到本机系统错误（{exc.errno}）"}
        except ValueError:
            result = {"status": "error", "error": "TAG 查询返回的数据格式无效"}
        result["checked_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        if not args.no_save:
            write_state(args.state or TAG_STATE, result)
        print(json.dumps(result, ensure_ascii=False))
        return int(result["status"] != "ok")

    args.state = args.state or STATE
    state = read_state(args.state)
    previous = state.get(args.actor, {})
    try:
        codex = codex_rate_limits()
    except (OSError, RuntimeError, TimeoutError) as exc:
        codex = str(exc)
    try:
        gemini = gemini_quota()
    except (OSError, RuntimeError, TimeoutError) as exc:
        gemini = str(exc)
    try:
        deepseek = deepseek_balance()
    except (OSError, RuntimeError, TimeoutError) as exc:
        deepseek = str(exc)
    try:
        grok = grok_quota()
    except (OSError, RuntimeError, TimeoutError) as exc:
        grok = str(exc)
    try:
        tag = tag_quota()
    except (OSError, RuntimeError, TimeoutError, subprocess.TimeoutExpired) as exc:
        tag = str(exc)
    output = render(codex, gemini, deepseek, grok, tag, previous)
    current = dict(previous)
    if not isinstance(codex, str):
        current["codex"] = codex
    if not isinstance(gemini, str):
        current["gemini"] = gemini
    if not isinstance(deepseek, str):
        current["deepseek"] = deepseek
    if not isinstance(grok, str):
        current["grok"] = grok
    if not isinstance(tag, str):
        current["tag"] = tag
    if current != previous and not args.no_save:
        state[args.actor] = current
        write_state(args.state, state)
    if args.card:
        print(json.dumps(build_card(codex, gemini, deepseek, grok, tag, previous), ensure_ascii=False))
    elif args.json:
        print(json.dumps({"actor": args.actor, "codex": codex, "gemini": gemini, "deepseek": deepseek,
                          "grok": grok, "tag": tag, "message": output}, ensure_ascii=False))
    else:
        print(output)


if __name__ == "__main__":
    raise SystemExit(main())
