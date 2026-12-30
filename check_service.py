#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OBSDNHOST 免费服务自动续期检查。

登录后打开服务页读取到期时间:
- 续期窗口未开启(没有 Renew 按钮)时打印阶段结论并退出 0,
  这只说明本轮无需续期,不等于续期成功。
- 有 Renew 按钮时点击续期;确认环节先检查页面金额,
  出现大于 0 的金额立刻停下报错,绝不付款。
- 续期后重新读取到期时间,与点击前比较,顺延了才报成功。

凭据只从环境变量读取:OBSD_EMAIL / OBSD_PASSWORD 必填,
TG_BOT_TOKEN / TG_CHAT_ID 可选(Telegram 通知)。
日志与通知只显示打码邮箱,绝不打印密码。
"""

import os
import re
import sys
import time
import random
from datetime import datetime

EMAIL = os.environ.get("OBSD_EMAIL") or ""
PASSWORD = os.environ.get("OBSD_PASSWORD") or ""
TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN") or ""
TG_CHAT_ID = os.environ.get("TG_CHAT_ID") or ""

BASE_URL = "https://obsdnhost.com"
SERVICE_PATH = "/services/234"


def masked_email() -> str:
    if "@" in EMAIL:
        name, domain = EMAIL.split("@", 1)
        if len(name) > 4:
            return f"{name[:2]}****{name[-2:]}@{domain}"
        return f"{name[:1]}****@{domain}"
    return "****"


def send_telegram_message(message: str):
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        print("ℹ️ Telegram 未配置,跳过通知")
        return
    try:
        import requests

        url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
        resp = requests.post(url, json={"chat_id": TG_CHAT_ID, "text": message}, timeout=10)
        if resp.ok:
            # 写通知标记,工作流兜底步骤看到标记就不再补发
            with open("/tmp/tg_notified", "w") as f:
                f.write("1")
            print("✅ Telegram 通知已发送")
        else:
            print(f"⚠️ Telegram 发送失败: HTTP {resp.status_code}")
    except Exception as e:
        print(f"⚠️ Telegram 发送失败: {type(e).__name__}")


def format_notification(status: str, extra: str = "", expiry: str = "") -> str:
    local_time = time.gmtime(time.time() + 8 * 3600)
    now = time.strftime("%Y-%m-%d %H:%M:%S", local_time)
    lines = [
        "🖥️ OBSDNHOST 续期通知",
        "",
        status,
        f"👤 登录账户: {masked_email()}",
    ]
    if expiry:
        lines.append(f"📅 到期时间: {expiry}")
    if extra:
        lines.append(extra)
    lines.append(f"⏱️ 检查时间: {now} (新加坡)")
    return "\n".join(lines)


def fail(status: str, detail: str = "", expiry: str = ""):
    print(f"❌ {status}" + (f": {detail}" if detail else ""))
    send_telegram_message(format_notification(f"❌ {status}", extra=detail, expiry=expiry))
    sys.exit(1)


# ---------- 基础工具 ----------
def js(sb, script, default=None, errors=None):
    try:
        result = sb.execute_script(script)
        return default if result is None else result
    except Exception as e:
        if errors is not None:
            errors.append(f"execute_script: {type(e).__name__}: {e}")
        try:
            result = sb.cdp.evaluate("(function(){ " + script + " })()")
            return default if result is None else result
        except Exception as e2:
            if errors is not None:
                errors.append(f"cdp.evaluate: {type(e2).__name__}: {e2}")
            return default


# ---------- Turnstile ----------
TURNSTILE_TOKEN_JS = """
try { if (window.turnstile && window.turnstile.getResponse) {
        var t = window.turnstile.getResponse(); if (t) return t; } } catch (e) {}
var el = document.querySelector('input[name="cf-turnstile-response"]');
return el ? (el.value || '') : '';
"""

TURNSTILE_EXISTS_JS = """
// 实测服务页卡片验证框是 iframe,标题含 Cloudflare security
// challenge;只按 src/class 检测会漏检(token 一直为 0)
if (document.querySelector(
    'input[name="cf-turnstile-response"], iframe[src*="challenges.cloudflare.com"], .cf-turnstile'
)) return true;
var frames = document.querySelectorAll('iframe');
for (var i = 0; i < frames.length; i++) {
    var t = (frames[i].title || '') + ' ' +
            (frames[i].getAttribute('aria-label') || '');
    if (/cloudflare/i.test(t)) return true;
}
return false;
"""

TS_COORDS_JS = """
function findWidget(root) {
    // 先找 iframe 本体(真实验证框约 300x65),容器可能宽得多,
    // 按容器左边缘点会点到空白处
    var frames = root.querySelectorAll('iframe[src*="challenges.cloudflare.com"]');
    for (var i = 0; i < frames.length; i++) {
        var fr = frames[i].getBoundingClientRect();
        if (fr.width > 50 && fr.height > 20) return frames[i];
    }
    var els = root.querySelectorAll('.cf-turnstile, [id*="cf-chl"]');
    for (var i = 0; i < els.length; i++) {
        var r = els[i].getBoundingClientRect();
        if (r.width > 50 && r.height > 20) return els[i];
    }
    var all = root.querySelectorAll('*');
    for (var j = 0; j < all.length; j++) {
        if (all[j].shadowRoot) {
            var f = findWidget(all[j].shadowRoot);
            if (f) return f;
        }
    }
    return null;
}
function boxFromTokenInput() {
    var el = document.querySelector('input[name="cf-turnstile-response"]');
    var cur = el ? el.parentElement : null;
    for (var k = 0; k < 6 && cur; k++) {
        var r = cur.getBoundingClientRect();
        if (r.width > 100 && r.width < 600 && r.height > 30 && r.height < 140) return cur;
        cur = cur.parentElement;
    }
    return null;
}
var hit = findWidget(document) || boxFromTokenInput();
if (!hit) return null;
hit.scrollIntoView({block: 'center'});
var hr = hit.getBoundingClientRect();
// 真实验证框约 300 宽;命中宽容器时验证框在容器内居中,
// 复选框在验证框左起约 30px 处,不能按容器左边缘算
var inset = hr.width > 320 ? (hr.width - 300) / 2 : 0;
return {cx: Math.round(hr.x + inset + 30), cy: Math.round(hr.y + hr.height / 2),
        w: Math.round(hr.width), h: Math.round(hr.height),
        iw: window.innerWidth, ih: window.innerHeight};
"""


def wait_turnstile_present(sb, timeout=12):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if js(sb, TURNSTILE_EXISTS_JS, False):
            return True
        time.sleep(1)
    return False


def turnstile_token(sb) -> str:
    token = js(sb, TURNSTILE_TOKEN_JS, "")
    return token if isinstance(token, str) else ""


def click_turnstile(sb) -> bool:
    coords = None
    deadline = time.time() + 10
    while time.time() < deadline:
        coords = js(sb, TS_COORDS_JS, None)
        if coords:
            break
        time.sleep(1)
    if coords:
        try:
            if hasattr(sb, "cdp") and hasattr(sb.cdp, "gui_click_x_y"):
                print(f"🖱️ 坐标点击 Turnstile ({coords['cx']},{coords['cy']}) "
                      f"框 {coords.get('w')}x{coords.get('h')} 窗口 {coords.get('iw')}x{coords.get('ih')}")
                sb.cdp.gui_click_x_y(int(coords["cx"]), int(coords["cy"]))
                return True
        except Exception as e:
            print(f"⚠️ 坐标点击失败: {type(e).__name__}")
    try:
        if hasattr(sb, "cdp") and hasattr(sb.cdp, "click_captcha"):
            print("🖱️ 兜底调用 cdp 点击验证框 ...")
            sb.cdp.click_captcha()
            return True
    except Exception as e:
        print(f"⚠️ click_captcha 出错: {type(e).__name__}")
    return False


def _wait_token(sb, secs=10) -> bool:
    deadline = time.time() + secs
    while time.time() < deadline:
        if turnstile_token(sb):
            return True
        time.sleep(1)
    return bool(turnstile_token(sb))


def solve_turnstile(sb, timeout=120, first_wait=6) -> bool:
    if turnstile_token(sb):
        return True
    time.sleep(first_wait)
    if turnstile_token(sb):
        print("✅ Turnstile 已通过(已获取 token)")
        return True
    # 依次试官方方法与坐标点击,每种后等 token;坐标点击在
    # GitHub 虚拟机上实测点不中(容器居中/屏幕坐标系差异),
    # 官方 uc_gui_click_captcha 自己算坐标并断开驱动点击
    attempts = []
    for name in ("uc_gui_click_captcha", "solve_captcha",
                 "uc_gui_handle_captcha"):
        fn = getattr(sb, name, None)
        if callable(fn):
            attempts.append((name, fn))
    attempts.append(("coords", lambda: click_turnstile(sb)))
    deadline = time.time() + timeout
    for name, fn in attempts:
        if time.time() >= deadline:
            break
        print(f"🖱️ 尝试 {name} 过 Turnstile...")
        try:
            fn()
        except Exception as e:
            print(f"⚠️ {name} 出错: {type(e).__name__}")
            continue
        if _wait_token(sb, 12):
            print(f"✅ Turnstile 已通过({name},已获取 token)")
            return True
        print(f"ℹ️ {name} 后未拿到 token")
    ok = bool(turnstile_token(sb))
    print(f"{'✅' if ok else '❌'} Turnstile {'已通过' if ok else '未通过'}")
    return ok


def handle_turnstile_if_present(sb) -> bool:
    """页面有 Turnstile 就处理;没有视为无需验证。返回是否拿到 token。"""
    if not wait_turnstile_present(sb):
        print("ℹ️ 未检测到 Turnstile")
        return True
    print("🛡️ 处理 Turnstile 验证...")
    if solve_turnstile(sb):
        return True
    print("⚠️ Turnstile 未通过,尝试兜底点击...")
    try:
        sb.cdp.click_captcha()
        sb.sleep(4)
    except Exception as e:
        print(f"⚠️ 兜底点击失败: {type(e).__name__}")
    return bool(turnstile_token(sb))


# ---------- 页面解析 ----------
# 例:Expires on Dec 24, 2026 20:25 (5 days from now)
#     You can renew from Dec 21, 2026 20:25
DATE_TIME_RE = r"([A-Za-z]{3,9}\s+\d{1,2},\s*\d{4}(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?)"


def parse_page_times(page_text: str):
    expiry_raw = ""
    renew_from_raw = ""
    m = re.search(r"[Ee]xpires\s+on\s+" + DATE_TIME_RE, page_text)
    if m:
        expiry_raw = m.group(1).strip()
    m = re.search(r"[Yy]ou can renew from\s+" + DATE_TIME_RE, page_text)
    if m:
        renew_from_raw = m.group(1).strip()
    return expiry_raw, renew_from_raw


def parse_datetime(raw: str):
    if not raw:
        return None
    cleaned = re.sub(r"\s+", " ", raw).strip()
    for fmt in ("%b %d, %Y %H:%M", "%B %d, %Y %H:%M", "%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(cleaned, fmt)
        except ValueError:
            continue
    return None


AMOUNT_RE = re.compile(r"(?:₹|Rs\.?|\$|USD|INR)\s*([0-9][0-9,]*(?:\.[0-9]+)?)")


def find_positive_amount(page_text: str):
    """只认应付类金额:同一行带 total/due/pay/invoice/checkout
    且大于 0。页面别处挂的套餐价(如 $0.49 升级广告)不算,
    实测曾因此误停续期。"""
    for line in page_text.splitlines():
        if not re.search(r"total|due|pay|invoice|checkout|amount",
                         line, re.I):
            continue
        for m in AMOUNT_RE.finditer(line):
            try:
                value = float(m.group(1).replace(",", ""))
            except ValueError:
                continue
            if value > 0:
                return m.group(0) + " | " + line.strip()[:80]
    return ""


# 找可见可点的按钮类元素并点击第一个文字匹配的;返回被点按钮文字,没找到返回空串
CLICK_BUTTON_JS = """
var pattern = new RegExp(arguments[0], 'i');
var els = document.querySelectorAll(
    'button, a, [role="button"], input[type="submit"], input[type="button"]');
for (var i = 0; i < els.length; i++) {
    var el = els[i];
    var text = (el.innerText || el.value || el.getAttribute('aria-label') || '').trim();
    if (!pattern.test(text)) continue;
    var r = el.getBoundingClientRect();
    var style = window.getComputedStyle(el);
    if (r.width === 0 || r.height === 0) continue;
    if (style.display === 'none' || style.visibility === 'hidden') continue;
    if (el.disabled || el.getAttribute('aria-disabled') === 'true') continue;
    el.scrollIntoView({block: 'center'});
    el.click();
    return text;
}
return '';
"""

FIND_BUTTON_JS = """
var pattern = new RegExp(arguments[0], 'i');
var els = document.querySelectorAll(
    'button, a, [role="button"], input[type="submit"], input[type="button"]');
for (var i = 0; i < els.length; i++) {
    var el = els[i];
    var text = (el.innerText || el.value || el.getAttribute('aria-label') || '').trim();
    if (!pattern.test(text)) continue;
    var r = el.getBoundingClientRect();
    var style = window.getComputedStyle(el);
    if (r.width === 0 || r.height === 0) continue;
    if (style.display === 'none' || style.visibility === 'hidden') continue;
    if (el.disabled || el.getAttribute('aria-disabled') === 'true') continue;
    return text;
}
return '';
"""


def click_button_matching(sb, pattern: str) -> str:
    try:
        result = sb.execute_script(CLICK_BUTTON_JS, pattern)
    except Exception:
        result = ""
    return result.strip() if isinstance(result, str) else ""


def find_button_matching(sb, pattern: str) -> str:
    try:
        result = sb.execute_script(FIND_BUTTON_JS, pattern)
    except Exception:
        result = ""
    return result.strip() if isinstance(result, str) else ""


def page_text(sb) -> str:
    # 用 innerText 取可见文字;get_page_text 实测会退回整页源码,
    # 日志里全是脚本样式、看不到成功/报错提示原文
    text = js(sb, "return document.body ? document.body.innerText : ''", "")
    if isinstance(text, str) and text.strip():
        return text
    try:
        return sb.get_page_text()
    except Exception:
        return ""


def open_service_page(sb):
    sb.open(BASE_URL + SERVICE_PATH)
    sb.wait_for_ready_state_complete()
    sb.sleep(3)


def main():
    print("#" * 25)
    print("   OBSDNHOST 自动续期检查")
    print("#" * 25)

    if not EMAIL or not PASSWORD:
        missing = []
        if not EMAIL:
            missing.append("OBSD_EMAIL")
        if not PASSWORD:
            missing.append("OBSD_PASSWORD")
        print(f"❌ 缺少必填环境变量: {', '.join(missing)},脚本终止。")
        sys.exit(1)

    print(f"👤 登录账户: {masked_email()}")

    from seleniumbase import SB

    headless = os.environ.get("HEADLESS", "false").lower() == "true"
    with SB(uc=True, headless=headless, locale_code="en-US") as sb:
        # 固定窗口 1920x1080:GitHub 虚拟机屏幕与本地不同,
        # 验证框定位与点击都在已知尺寸下算,不能靠默认窗口猜
        try:
            sb.set_window_size(1920, 1080)
        except Exception:
            pass
        print("🖥️ 窗口尺寸: " + str(js(sb, "return window.innerWidth + 'x' + window.innerHeight", "?")))
        # ---- 登录(单轮只试 1 次,悠着点) ----
        print(f"🌐 打开登录页 {BASE_URL}/login")
        try:
            sb.open(BASE_URL + "/login")
            sb.wait_for_ready_state_complete()
            sb.sleep(3)
            print("📧 填写邮箱...")
            sb.input('input[type="email"], input[name="email"]', EMAIL)
            sb.sleep(1)
            print("🔑 填写密码...")
            sb.input('input[type="password"]', PASSWORD)
            sb.sleep(2)
        except Exception as e:
            fail("登录失败", f"打开登录页或填写表单异常: {type(e).__name__}")

        if not handle_turnstile_if_present(sb):
            # 没拿到 token 不提交登录,提交了只会被退回登录页
            fail("Turnstile 验证失败", "未拿到验证 token,未提交登录")

        try:
            clicked = click_button_matching(sb, r"sign\s*in|log\s*in|login")
            if not clicked:
                sb.click('button[type="submit"]')
                clicked = "submit"
            print(f"🖱️ 提交登录: {clicked}")
            sb.sleep(6)
            sb.wait_for_ready_state_complete()
        except Exception as e:
            fail("登录失败", f"提交登录异常: {type(e).__name__}")

        # ---- 打开服务页确认登录成功 ----
        open_service_page(sb)
        current_url = sb.get_current_url()
        text = page_text(sb)
        print(f"📝 当前URL: {current_url}")
        if "/login" in current_url or not ("Pico-Free-Tier" in text or "Renewal" in text):
            fail("登录失败", "登录后未到达服务页,可能密码错误或被验证拦下")
        print("✅ 登录成功,已到达服务页")

        expiry_raw, renew_from_raw = parse_page_times(text)
        if expiry_raw:
            print(f"📅 到期时间原文: Expires on {expiry_raw}")
        else:
            print("⚠️ 未能解析到期时间原文")
        if renew_from_raw:
            print(f"🕐 可续期时间原文: You can renew from {renew_from_raw}")

        # ---- 找续期按钮 ----
        # 实际页面(主人 2026-12-22 04:32 新加坡截图确认):Renewal
        # 卡片右侧紫色按钮,文字就是 Renew;按钮上方有 Turnstile
        # 组件,须先过验证再点。页面时间为印度时间(UTC+5:30):
        # 截图时新加坡 04:32、页面 Generated 2:02 AM,差 2.5 小时。
        renew_text = find_button_matching(sb, r"^renew$") or find_button_matching(sb, r"renew")
        if renew_text and re.search(r"renew\s+in|cooldown", renew_text, re.I):
            print(f"⏳ 续期冷却中(按钮文字: '{renew_text}'),本轮不点击。")
            print("🏁 脚本执行完毕")
            return
        if not renew_text:
            print("⏳ 续期窗口未开启:服务页上没有 Renew 按钮,本轮无需续期。")
            print("ℹ️ 阶段结论:窗口未开启不等于续期成功,等窗口开启后再续。")
            print("🏁 脚本执行完毕")
            return

        print(f"✅ 续期按钮可用: '{renew_text}',开始续期...")
        expiry_before = parse_datetime(expiry_raw)

        # Renewal 卡片里按钮上方有 Turnstile,先过验证再点 Renew。
        # 实测:登录已通、按钮文字 Renew 找到,但 JS 点击失败——
        # 多半按钮在卡片验证通过前是禁用态,或 JS click 不触发。
        # 循环:过卡片验证 -> 多种方式点 -> 没点上等几秒重试
        clicked = ""
        for attempt in range(1, 3):
            # 实测运行 #38:点击前卡片 token 长度为 0 就点了 Renew,
            # 到期未顺延——卡片验证没过,点击不提交。必须先拿到
            # token 才点;检测不到组件也直接试官方点击方法,
            # 不能因为选择器没命中就跳过验证
            if not turnstile_token(sb):
                # 先把 Renewal 卡片滚进视野,验证框在视野外时
                # 组件可能不加载、官方点击也点不中
                js(sb, """
var els = document.querySelectorAll('button');
for (var i = 0; i < els.length; i++) {
    if ((els[i].innerText || '').trim() === 'Renew') {
        els[i].scrollIntoView({block: 'center'});
        return true;
    }
}
return false;
""", False)
                sb.sleep(2)
                present = wait_turnstile_present(sb, timeout=10)
                if not present:
                    # 主人指出:不点紫色 Renew,验证框可能不弹出来。
                    # 先点一次 Renew 触发验证框,再重新检测
                    print("🖱️ 未检测到验证框,先点 Renew 触发...")
                    js(sb, """
var els = document.querySelectorAll('button');
for (var i = 0; i < els.length; i++) {
    if ((els[i].innerText || '').trim() === 'Renew') {
        els[i].click();
        return true;
    }
}
return false;
""", False)
                    sb.sleep(3)
                    present = wait_turnstile_present(sb, timeout=10)
                    print(f"🛡️ 点 Renew 后组件检测: {present}")
                # 诊断:页面所有 iframe 标题/地址,定位认错时看日志
                frames = js(sb, """
var out = [];
var fs = document.querySelectorAll('iframe');
for (var i = 0; i < fs.length; i++) {
    out.push((fs[i].title || '(无标题)') + ' | ' +
             (fs[i].src || '').slice(0, 60));
}
return out;
""", [])
                for fr in frames or []:
                    print(f"🖼️ iframe: {fr}")
                print(f"🛡️ 第 {attempt} 次处理 Renewal 卡片 Turnstile"
                      f"(组件检测: {present})...")
                handle_turnstile_if_present(sb)
                if not turnstile_token(sb):
                    for name in ("uc_gui_click_captcha", "solve_captcha"):
                        fn = getattr(sb, name, None)
                        if not callable(fn):
                            continue
                        print(f"🖱️ 卡片验证兜底尝试 {name}...")
                        try:
                            fn()
                        except Exception as e:
                            print(f"⚠️ {name} 出错: {type(e).__name__}")
                        if _wait_token(sb, 15):
                            break
                print(f"ℹ️ 卡片 token 长度: {len(turnstile_token(sb))}")
                if not turnstile_token(sb):
                    print("⚠️ 卡片验证未拿到 token,本轮不点 Renew,重试")
                    sb.sleep(5)
                    continue
            # 真鼠标点击优先:实测 text/JS 点击能命中但不提交续期,
            # 手动真点击 Renew 后直接续期成功(无确认弹窗)。
            # gui_click_element 的 contains 是子串匹配,可能点偏;
            # 改为 JS 精确找文字为 Renew 的按钮、滚动居中后按
            # 中心坐标真鼠标点击,并把坐标/token/按钮状态打日志
            print(f"ℹ️ 点击前卡片 token 长度: {len(turnstile_token(sb))}")
            coords = js(sb, """
var els = document.querySelectorAll('button');
for (var i = 0; i < els.length; i++) {
    var t = (els[i].innerText || '').trim();
    if (t !== 'Renew') continue;
    els[i].scrollIntoView({block: 'center'});
    var r = els[i].getBoundingClientRect();
    return {cx: Math.round(r.x + r.width / 2),
            cy: Math.round(r.y + r.height / 2),
            w: Math.round(r.width), h: Math.round(r.height),
            disabled: !!els[i].disabled,
            iw: window.innerWidth, ih: window.innerHeight};
}
return null;
""", None)
            if coords:
                # 诊断:坐标点上实际是什么元素,定位错了日志能看出来
                at_point = js(sb, f"""
var el = document.elementFromPoint({int(coords['cx'])}, {int(coords['cy'])});
return el ? (el.tagName + ':' + (el.innerText || '').trim().slice(0, 40)) : 'null';
""", "")
                print(f"🎯 坐标点上元素: {at_point}")
                print(f"🖱️ Renew 按钮中心 ({coords['cx']},{coords['cy']}) "
                      f"尺寸 {coords['w']}x{coords['h']} "
                      f"disabled={coords['disabled']} "
                      f"窗口 {coords['iw']}x{coords['ih']}")
                try:
                    sb.sleep(1)
                    # 实测坐标真点击点准但不提交,改 JS 精确点按钮
                    clicked = js(sb, """
var els = document.querySelectorAll('button');
for (var i = 0; i < els.length; i++) {
    if ((els[i].innerText || '').trim() === 'Renew') {
        els[i].scrollIntoView({block: 'center'});
        els[i].click();
        return 'Renew(js)';
    }
}
return '';
""", "") or ""
                    if not clicked:
                        sb.cdp.gui_click_x_y(int(coords["cx"]), int(coords["cy"]))
                        clicked = "Renew(gui-xy)"
                except Exception as e:
                    print(f"⚠️ 坐标真点击失败: {type(e).__name__}")
                    clicked = ""
            if not clicked:
                try:
                    sb.uc_click('button:contains("Renew")')
                    clicked = "Renew(uc)"
                except Exception:
                    clicked = ""
            if not clicked:
                clicked = click_button_matching(sb, r"^renew$")
            if not clicked:
                try:
                    sb.click("text=Renew", timeout=3)
                    clicked = "Renew(text)"
                except Exception:
                    pass
            if not clicked:
                try:
                    sb.uc_click("text=Renew")
                    clicked = "Renew(uc)"
                except Exception:
                    pass
            if not clicked:
                # 备用定位(不靠文字):Renewal 卡片里验证框下方
                # 唯一的实心按钮。特征实测:role=button、无 href、
                # 未勾验证也可点;同页 Access Panel 是 link 不混淆
                clicked = js(sb, """
var cards = document.querySelectorAll('div, section');
for (var i = 0; i < cards.length; i++) {
    var t = cards[i].innerText || '';
    if (t.indexOf('Renewal') === -1 || t.indexOf('Expires on') === -1) continue;
    var btns = cards[i].querySelectorAll('button');
    for (var j = 0; j < btns.length; j++) {
        var r = btns[j].getBoundingClientRect();
        if (r.width > 0 && r.height > 0 && !btns[j].disabled) {
            btns[j].scrollIntoView({block: 'center'});
            btns[j].click();
            return 'Renew(card-fallback:' + (btns[j].innerText || '').trim() + ')';
        }
    }
}
return '';
""", "") or ""
            if clicked:
                break
            print(f"ℹ️ 第 {attempt} 次 Renew 点击未生效,等 5 秒重试")
            sb.sleep(5)
        if not clicked:
            fail("续期失败", "续期按钮点击失败", expiry=expiry_raw)
        print(f"🖱️ 已点击续期按钮: {clicked}")
        sb.sleep(8)
        # 诊断:点击后页面所有按钮文字,看有没有确认弹窗
        btns = js(sb, """
var out = [];
var els = document.querySelectorAll('button');
for (var i = 0; i < els.length; i++) {
    var t = (els[i].innerText || '').trim();
    if (t) out.push(t.slice(0, 40));
}
return out;
""", [])
        print(f"🔘 点击后按钮: {btns}")
        sb.wait_for_ready_state_complete()
        # 点击后页面反馈原文(成功/报错提示),便于定位没提交原因
        for line in page_text(sb).splitlines():
            if re.search(r"renew|success|error|verif|fail|invalid",
                         line, re.I) and line.strip():
                print(f"📄 点击后页面: {line.strip()[:120]}")

        # ---- 处理确认弹窗 / 账单页 ----
        # 逐个点 Confirm/Continue/Checkout 类按钮;点之前先查应付
        # 金额(带 total/due/pay/invoice 且大于 0)立刻停下,绝不
        # 付款。页面别处的套餐广告价不算,曾误停过一次。
        confirm_pattern = r"confirm|continue|checkout|complete\s+order|place\s+order|proceed"
        for step in range(1, 7):
            text = page_text(sb)
            amount = find_positive_amount(text)
            if amount:
                fail("续期已停下", f"页面出现大于 0 的金额({amount}),未付款,请主人手动确认",
                     expiry=expiry_raw)

            if wait_turnstile_present(sb, timeout=3) and not turnstile_token(sb):
                if not handle_turnstile_if_present(sb):
                    fail("续期失败", "续期环节 Turnstile 验证未通过", expiry=expiry_raw)

            # 实测 #43:点 Renew 后按钮清单里有 Confirm/Cancel,
            # 是确认弹窗;find_button_matching 没认出来。先 JS
            # 精确点文字为 Confirm 的按钮
            js_confirm = js(sb, """
var els = document.querySelectorAll('button');
for (var i = 0; i < els.length; i++) {
    if ((els[i].innerText || '').trim() === 'Confirm') {
        els[i].scrollIntoView({block: 'center'});
        els[i].click();
        return 'Confirm(js)';
    }
}
return '';
""", "") or ""
            if js_confirm:
                print(f"🖱️ 第 {step} 步点击确认按钮: {js_confirm}")
                sb.sleep(8)
                sb.wait_for_ready_state_complete()
                continue
            confirm_text = find_button_matching(sb, confirm_pattern)
            if not confirm_text:
                print(f"ℹ️ 第 {step} 步:没有更多确认按钮,进入结果核对")
                break
            clicked = click_button_matching(sb, confirm_pattern)
            print(f"🖱️ 第 {step} 步点击确认按钮: {clicked}")
            sb.sleep(5)
            sb.wait_for_ready_state_complete()

        # ---- 核对到期时间是否顺延 ----
        open_service_page(sb)
        text = page_text(sb)
        new_expiry_raw, new_renew_from_raw = parse_page_times(text)
        if new_expiry_raw:
            print(f"📅 续期后到期时间原文: Expires on {new_expiry_raw}")
        if new_renew_from_raw:
            print(f"🕐 续期后可续期时间原文: You can renew from {new_renew_from_raw}")

        expiry_after = parse_datetime(new_expiry_raw)
        extended = False
        if expiry_before and expiry_after:
            extended = expiry_after > expiry_before
        elif new_expiry_raw and expiry_raw:
            extended = new_expiry_raw != expiry_raw

        if extended:
            print(f"✅ 续期成功,到期时间已顺延: {expiry_raw} -> {new_expiry_raw}")
            send_telegram_message(
                format_notification("✅ 续期成功", expiry=new_expiry_raw)
            )
        else:
            fail("续期未成功", "点击续期后到期时间未顺延,请登录后台检查",
                 expiry=new_expiry_raw or expiry_raw)

        print("🏁 脚本执行完毕")


if __name__ == "__main__":
    main()
