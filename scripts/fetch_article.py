#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""article-clipper · 抓文章：正文 + 正文里的图片全部下载到本地

用法:
    python fetch_article.py "<文章链接>" [--out <输出目录>] [--max-images 30] [--json]

输出（写到 <输出目录>；不传 --out 就在当前目录建 "剪藏-<日期>-<短标题>"）:
    raw.md        原文文字，图片以 ![图1](images/img_01.png) 占位
    images/       正文图片，按出现顺序 img_01.png / img_02.jpg ...
    meta.json     标题 / 公众号 / 发布日期 / 原文链接 / 图片清单

零第三方依赖，只用 Python 标准库（3.8+ 即可）。
"""

import argparse
import html as htmllib
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

BASE_HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/*,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9",
}

IMG_HEADERS = {
    "User-Agent": UA,
    "Referer": "https://mp.weixin.qq.com/",
}

BLOCK_TAGS = {
    "p", "div", "section", "h1", "h2", "h3", "h4", "h5", "h6", "li",
    "blockquote", "tr", "table", "ul", "ol", "br", "hr", "figure",
    "figcaption", "pre", "dd", "dt",
}
# 正文里出现也直接丢掉的标签（不是文章内容）
SKIP_TAGS = {"script", "style", "noscript", "svg", "iframe", "template",
             "mpvoice", "mpvideo", "mpvideosnap", "mp-common-videosnap"}

# 正文区里混进来的界面噪声行（不是文章内容），看到就丢
NOISE_LINES = {"预览时标签不可点", "微信扫一扫", "微信扫一扫关注该公众号",
               "继续滑动看下一个", "向上滑动看下一个", "知道了", "轻触阅读原文",
               "阅读原文", "留言", "收藏", "在看", "分享", "赞"}

# 公众号拦截 / 失效页的典型文案
BLOCK_MARKS = [
    "该内容已被发布者删除", "此内容因违规无法查看", "该内容已被删除",
    "内容已被删除", "此内容发送失败无法查看", "该公众号已迁移",
    "该内容暂时无法查看", "微信公众平台 环境异常", "完成验证后即可继续访问",
]


# --------------------------------------------------------------------------- #
# 抓取
# --------------------------------------------------------------------------- #
def http_get(url, headers=None, timeout=30, retries=2):
    req = urllib.request.Request(url, headers=headers or BASE_HEADERS)
    last = None
    for i in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read(), dict(r.headers)
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as e:
            last = e
            if i < retries:
                time.sleep(1.5)
    raise last  # type: ignore[misc]


def decode_html(raw: bytes) -> str:
    head = raw[:4096].lower()
    if b"charset=gbk" in head or b"charset=gb2312" in head or b"charset='gbk" in head:
        return raw.decode("gbk", "ignore")
    return raw.decode("utf-8", "ignore")


# --------------------------------------------------------------------------- #
# 正文解析
# --------------------------------------------------------------------------- #
class BodyParser(HTMLParser):
    """把正文区解析成顺序事件：('text', 段落) / ('img', url, attrs)。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.events = []
        self._buf = []
        self._skip = 0

    def _flush(self):
        s = "".join(self._buf)
        self._buf = []
        s = s.replace("\xa0", " ").replace("\u3000", " ")
        s = re.sub(r"\s+", " ", s).strip()
        if s:
            self.events.append(("text", s))

    def handle_starttag(self, tag, attrs):
        if tag in SKIP_TAGS:
            self._skip += 1
            return
        if self._skip:
            return
        if tag == "img":
            a = {k.lower(): (v or "") for k, v in attrs}
            src = a.get("data-src") or a.get("src") or ""
            if src:
                self.events.append(("img", src, a))
            return
        if tag in BLOCK_TAGS:
            self._flush()

    def handle_startendtag(self, tag, attrs):
        if tag == "img":
            self.handle_starttag(tag, attrs)
        elif tag in BLOCK_TAGS:
            self._flush()

    def handle_endtag(self, tag):
        if tag in SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
            return
        if self._skip:
            return
        if tag in BLOCK_TAGS:
            self._flush()

    def handle_data(self, data):
        if not self._skip:
            self._buf.append(data)

    def close(self):
        super().close()
        self._flush()
        self.events = [e for e in self.events
                       if not (e[0] == "text" and e[1].strip(" \u200b") in NOISE_LINES)]


def wechat_content_region(page: str) -> str:
    """取出公众号正文区（id=js_content 的 div），去掉尾部作者/标签/二维码区。"""
    i = page.find('id="js_content"')
    if i < 0:
        return ""
    start = page.rfind("<div", 0, i)
    if start < 0:
        start = i
    end = len(page)
    for marker in ('id="js_tags"', 'id="js_toobar', 'class="rich_media_tool',
                   'id="js_pc_qr_code"', 'id="js_article_bottom_area"',
                   'id="content_bottom_area"'):
        p = page.find(marker, i)
        if p > 0:
            end = min(end, p)
    return page[start:end]


def generic_region(page: str) -> str:
    """普通网页：优先 <article>，否则整页（脚本样式会在解析时被丢掉）。"""
    m = re.search(r"<article\b.*?</article>", page, re.S | re.I)
    if m and len(m.group(0)) > 800:
        return m.group(0)
    body = re.search(r"<body\b.*?</body>", page, re.S | re.I)
    return body.group(0) if body else page


# --------------------------------------------------------------------------- #
# 元信息
# --------------------------------------------------------------------------- #
def _meta_content(page: str, key: str) -> str:
    for tag in re.finditer(r"<meta\b[^>]*>", page, re.I):
        t = tag.group(0)
        if re.search(r'(?:property|name|itemprop)=["\']%s["\']' % re.escape(key), t, re.I):
            c = re.search(r'content=["\']([^"\']*)["\']', t, re.I)
            if c:
                return htmllib.unescape(c.group(1)).strip()
    return ""


def _js_var(page: str, name: str) -> str:
    for pat in (
        r'var\s+%s\s*=\s*htmlDecode\(\s*["\'](.*?)["\']\s*\)' % name,
        r'var\s+%s\s*=\s*["\'](.*?)["\']' % name,
        r'window\.%s\s*=\s*["\'](.*?)["\']' % name,
    ):
        m = re.search(pat, page)
        if m:
            return htmllib.unescape(m.group(1)).strip()
    return ""


def _strip_tags(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", s)).strip()


def _clean_title(t: str) -> str:
    """标题不许是 JS 代码 / 超长串（失效链接页会把脚本塞进 msg_title）。"""
    t = (t or "").strip()
    if not t or len(t) > 120:
        return ""
    for bad in ("=>", "{", "}", "function", "window.", "document.", "\n", "var "):
        if bad in t:
            return ""
    return t


def read_meta(page: str, url: str):
    title = _clean_title(_js_var(page, "msg_title")) or _clean_title(_meta_content(page, "og:title"))
    if not title:
        m = re.search(r'id="activity-name"[^>]*>(.*?)<', page, re.S)
        title = _clean_title(_strip_tags(m.group(1))) if m else ""
    if not title:
        m = re.search(r"<title[^>]*>(.*?)</title>", page, re.S | re.I)
        title = _clean_title(_strip_tags(m.group(1))) if m else ""
    if not title:
        title = _clean_title(_meta_content(page, "twitter:title"))

    account = _js_var(page, "nickname") or _js_var(page, "user_name")
    if not account:
        m = re.search(r'id="js_name"[^>]*>(.*?)<', page, re.S)
        account = _strip_tags(m.group(1)) if m else ""
    if not account:
        account = _meta_content(page, "og:article:author") or _meta_content(page, "author")

    author = _js_var(page, "author")
    if not author:
        m = re.search(r'id="js_author_name"[^>]*>(.*?)<', page, re.S)
        author = _strip_tags(m.group(1)) if m else ""

    ts = _js_var(page, "ct")
    date = ""
    if ts.isdigit():
        date = datetime.fromtimestamp(int(ts), timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    if not date:
        m = re.search(r'var\s+createTime\s*=\s*[\'"]([\d-]{8,10})', page)
        if m:
            date = m.group(1)
    if not date:
        pub = _meta_content(page, "article:published_time") or _meta_content(page, "og:release_date")
        m = re.match(r"(\d{4}-\d{2}-\d{2})", pub or "")
        if m:
            date = m.group(1)

    digest = _js_var(page, "msg_desc") or _meta_content(page, "og:description") or _meta_content(page, "description")
    return title, account, author, date, digest


# --------------------------------------------------------------------------- #
# 图片
# --------------------------------------------------------------------------- #
def clean_img_url(u: str) -> str:
    u = htmllib.unescape(u or "").strip()
    u = u.split("#")[0]
    # 公众号默认会带 tp=webp（返回 webp），去掉它拿到原图（png/jpg）
    u = u.replace("&tp=webp", "").replace("?tp=webp&", "?").replace("?tp=webp", "")
    return u


def img_worth(a: dict):
    """判断是不是正文图（过滤表情、图标、头像、极扁装饰条）。返回 (bool, w, h)。"""
    try:
        w = int(float(a.get("data-w") or 0))
    except ValueError:
        w = 0
    try:
        ratio = float(a.get("data-ratio") or 0)
    except ValueError:
        ratio = 0.0
    cls = (a.get("class") or "").lower()
    if "emoji" in cls or "avatar" in cls or "icon" in cls:
        return False, w, int(w * ratio) if (w and ratio) else 0
    if w and w < 150:
        return False, w, int(w * ratio) if ratio else 0
    h = int(w * ratio) if (w and ratio) else 0
    if h and h < 80:
        return False, w, h
    return True, w, h


def sniff_ext(data: bytes, content_type: str, url: str) -> str:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:2] == b"BM":
        return "bmp"
    ct = (content_type or "").lower()
    for k, v in (("png", "png"), ("jpeg", "jpg"), ("jpg", "jpg"), ("webp", "webp"), ("gif", "gif")):
        if k in ct:
            return v
    m = re.search(r"wx_fmt=([a-z]+)", url)
    if m and m.group(1) in ("png", "jpg", "jpeg", "gif", "webp"):
        return "jpg" if m.group(1) == "jpeg" else m.group(1)
    return "jpg"


def try_webp_to_png(data: bytes):
    """装了 Pillow 就把 webp 转成 png（更保险）；没装原样返回。"""
    try:
        from PIL import Image  # type: ignore
        im = Image.open(io.BytesIO(data))
        if im.mode not in ("RGB", "RGBA"):
            im = im.convert("RGBA" if "A" in im.mode else "RGB")
        out = io.BytesIO()
        im.save(out, format="PNG")
        return out.getvalue(), "png"
    except Exception:
        return data, "webp"


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #
def slugify(title: str, n: int = 16) -> str:
    s = title or ""
    s = re.sub(r'[\\/:*?"<>|\r\n\t]', "", s)
    s = re.sub(r"\s+", "", s)
    s = re.sub(r"[，。！？、；：,.!?;:'\"“”‘’（）()\[\]【】「」『』《》〈〉…·—\-]", "", s)
    return s[:n] or "article"


def fetch_and_save(url: str, out_dir: str, max_images: int = 30, page: str = None):
    url = url.strip()
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    is_wx = host in ("mp.weixin.qq.com", "weixin.qq.com") and "/s" in (parsed.path or "")

    if page is None:
        raw, _hdrs = http_get(url)
        page = decode_html(raw)

    # 拦截 / 失效
    plain_head = re.sub(r"<script.*?</script>|<style.*?</style>", " ", page[:60000], flags=re.S)
    plain_head = re.sub(r"<[^>]+>", " ", plain_head)
    for mk in BLOCK_MARKS:
        if mk in plain_head:
            return {"status": "blocked", "message": mk, "url": url, "out_dir": out_dir}

    title, account, author, date, digest = read_meta(page, url)
    region = wechat_content_region(page) if is_wx else generic_region(page)
    if not region:
        region = page  # 兜底：整页

    bp = BodyParser()
    bp.feed(region)
    bp.close()

    # 逐张下载
    os.makedirs(os.path.join(out_dir, "images"), exist_ok=True)
    images = []
    blocks = []            # ('text', str) | ('img', n)
    seen = {}
    skipped = 0
    truncated = 0
    seen_text = False
    for kind, *rest in bp.events:
        if kind == "text":
            blocks.append(("text", rest[0]))
            seen_text = True
            continue
        src, attrs = rest[0], rest[1]
        u = clean_img_url(src)
        if not u.startswith("http"):
            skipped += 1
            continue
        if ".svg" in u.lower() or "wx_fmt=svg" in u:
            skipped += 1
            continue
        ok, w, h = img_worth(attrs)
        if not ok:
            skipped += 1
            continue
        if u in seen:
            blocks.append(("img", seen[u]))
            continue
        if len(images) >= max_images:
            truncated += 1
            continue
        try:
            data, hdrs = http_get(u, headers=IMG_HEADERS, timeout=30, retries=1)
        except Exception:
            skipped += 1
            continue
        if len(data) < 512:
            skipped += 1
            continue
        ext = sniff_ext(data, hdrs.get("Content-Type", ""), u)
        if ext == "webp":
            data, ext = try_webp_to_png(data)
        n = len(images) + 1
        fname = "img_%02d.%s" % (n, ext)
        with open(os.path.join(out_dir, "images", fname), "wb") as f:
            f.write(data)
        t = _strip_tags(attrs.get("alt") or attrs.get("data-caption") or "")
        images.append({"n": n, "file": "images/" + fname, "width": w or None,
                       "height": h or None, "alt": t, "before_text": not seen_text,
                       "source_url": u})
        seen[u] = n
        blocks.append(("img", n))

    # 正文太少又没图：多半是失效页 / 验证页 / 改版，别当文章存
    chars_preview = sum(len(v) for k, v in blocks if k == "text")
    if chars_preview < 120 and not images:
        snippet = " / ".join(v for k, v in blocks if k == "text")[:60] or "页面没有正文文字"
        return {"status": "empty", "message": "只抓到 %d 字、%d 张图（%s）" % (chars_preview, len(images), snippet),
                "url": url, "title": title, "out_dir": out_dir}

    # 写 raw.md
    lines = ["# %s" % (title or "（未取到标题）"), ""]
    lines.append("> 来源：%s%s" % (account or "（未取到公众号名）", (" · " + date) if date else ""))
    if author and author != account:
        lines.append("> 作者：%s" % author)
    lines.append("> 原文：%s" % url)
    if digest:
        lines.append("> 摘要：%s" % digest)
    lines.append("")
    lines.append("---")
    lines.append("")
    for kind, val in blocks:
        if kind == "text":
            lines.append(val)
            lines.append("")
        else:
            im = images[val - 1]
            alt = ("图%d %s" % (val, im["alt"])).strip()
            lines.append("![%s](%s)" % (alt, im["file"]))
            lines.append("")
    chars = sum(len(t.strip()) for k, t in [(k, v) for k, v in blocks if k == "text"])
    if not blocks:
        return {"status": "empty", "message": "正文区没取到任何文字和图片（页面可能要验证/已改版）",
                "url": url, "title": title, "out_dir": out_dir}
    lines.append("---")
    lines.append("")
    lines.append("*article-clipper 抓取：正文约 %d 字，正文图 %d 张%s。图片在 images/，按顺序对应文内 图1…图%d。*" % (
        chars, len(images),
        ("，另有 %d 张小图/装饰已忽略" % skipped) if skipped else "",
        len(images)))
    if truncated:
        lines.append("")
        lines.append("*（正文图超过 %d 张，后 %d 张没有下载）*" % (max_images, truncated))

    raw_md = os.path.join(out_dir, "raw.md")
    with open(raw_md, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    meta = {
        "status": "ok",
        "kind": "wechat" if is_wx else "generic",
        "url": url,
        "title": title,
        "account": account,
        "author": author,
        "date": date,
        "digest": digest,
        "out_dir": os.path.abspath(out_dir),
        "raw_md": os.path.abspath(raw_md),
        "chars": chars,
        "image_count": len(images),
        "skipped_small": skipped,
        "truncated": truncated,
        "images": images,
        "note_name": "%s-%s.md" % (date or datetime.now().strftime("%Y-%m-%d"), slugify(title)),
        "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    with open(os.path.join(out_dir, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    return meta


def main():
    ap = argparse.ArgumentParser(description="抓文章：正文 + 图片下载到本地（article-clipper）")
    ap.add_argument("url", nargs="?", default="", help="文章链接（公众号 mp.weixin.qq.com/s/...）")
    ap.add_argument("--out", default="", help="输出目录（默认当前目录下 剪藏-<日期>-<短标题>）")
    ap.add_argument("--max-images", type=int, default=30, help="最多下载多少张正文图（默认 30）")
    ap.add_argument("--html-file", default="", help="不联网：解析本地保存的网页 html 文件")
    ap.add_argument("--json", action="store_true", help="只输出 meta json")
    args = ap.parse_args()

    page = None
    url = (args.url or "").strip()
    if args.html_file:
        with open(args.html_file, "rb") as f:
            page = decode_html(f.read())
        if not url:
            m = re.search(r'<meta[^>]+property=["\']og:url["\'][^>]+content=["\']([^"\']+)', page)
            url = m.group(1) if m else "（本地文件）"
    if not url and not args.html_file:
        ap.error("要给一个文章链接，或者用 --html-file 指定本地网页")

    # 先在临时位置拿标题，再定最终目录
    if args.out:
        out_dir = args.out
    else:
        out_dir = os.path.join(os.getcwd(), "剪藏-" + datetime.now().strftime("%Y-%m-%d") + "-pending")
    os.makedirs(out_dir, exist_ok=True)

    try:
        meta = fetch_and_save(url, out_dir, max_images=args.max_images, page=page)
    except Exception as e:  # noqa
        msg = {"status": "error", "message": "%s: %s" % (type(e).__name__, e), "url": url, "out_dir": out_dir}
        if args.json:
            print(json.dumps(msg, ensure_ascii=False, indent=2))
        else:
            print("抓取失败：%s" % msg["message"])
            print("可能原因：链接打不开 / 需要登录 / 网络不通。可以让用户把全文复制粘贴过来，或改天再试。")
        sys.exit(2)

    # 没显式给 --out：抓完把目录名补成真标题
    if not args.out and meta.get("status") == "ok" and meta.get("title"):
        final_dir = os.path.join(os.getcwd(), "剪藏-%s-%s" % (
            meta.get("date") or datetime.now().strftime("%Y-%m-%d"), slugify(meta["title"])))
        if os.path.abspath(final_dir) != os.path.abspath(out_dir) and not os.path.exists(final_dir):
            try:
                os.rename(out_dir, final_dir)
                meta["out_dir"] = os.path.abspath(final_dir)
                meta["raw_md"] = os.path.join(meta["out_dir"], "raw.md")
                for im in meta.get("images", []):
                    pass
                with open(os.path.join(meta["out_dir"], "meta.json"), "w", encoding="utf-8") as f:
                    json.dump(meta, f, ensure_ascii=False, indent=2)
                out_dir = final_dir
            except OSError:
                pass
        elif os.path.exists(final_dir) and os.path.abspath(final_dir) != os.path.abspath(out_dir):
            # 重名：把 pending 目录挪进去合并（极少见，忽略即可）
            pass

    if args.json:
        print(json.dumps(meta, ensure_ascii=False, indent=2))
    else:
        if meta.get("status") == "ok":
            print("抓到：%s" % meta["title"])
            print("来源：%s%s" % (meta["account"] or "-", (" · " + meta["date"]) if meta.get("date") else ""))
            print("正文：约 %d 字，正文图 %d 张%s" % (
                meta["chars"], meta["image_count"],
                ("（忽略小图 %d 张）" % meta["skipped_small"]) if meta.get("skipped_small") else ""))
            if meta.get("truncated"):
                print("注意：正文图超过上限，%d 张未下载" % meta["truncated"])
            print("输出：%s" % meta["out_dir"])
            print("  raw.md / meta.json / images/（img_01 … img_%02d）" % meta["image_count"])
            if meta["image_count"] == 0:
                print("这篇没有正文图，纯文字处理。")
        elif meta.get("status") == "blocked":
            print("抓不到正文：%s" % meta.get("message"))
            print("退路：请用户长按复制全文粘过来；或在浏览器打开后截图发来。")
            sys.exit(2)
        elif meta.get("status") == "empty":
            print("抓不到正文：%s" % meta.get("message"))
            print("退路：请用户长按复制全文粘过来；或在浏览器打开后截图发来。")
            sys.exit(2)


if __name__ == "__main__":
    main()
