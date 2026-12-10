# -*- coding: utf-8 -*-
"""提交 / 打包前的敏感信息扫描。

用法：
    python tools/scan_pii.py .              # 扫当前目录
    python tools/scan_pii.py 源代码 V2.1.3.py

命中任何一条返回 1，并打印「文件:行号  命中的类别」。

为什么要有这个：
exe 不是黑盒。源码里每一个字符串字面量（含 docstring、界面文案、正则、
硬编码的示例数据）都会以明文进 .pyc，用 marshal 直接读得出来，不需要反编译。
所以「源码里没有」是唯一有效的防线 —— 打包工具挡不住字符串提取。
"""
import os
import re
import sys

# ---- 通用规则：只写正则形态，不要在这里写具体值 ----
RULES = [
    # 本机绝对路径（Windows / macOS / Linux 家目录）
    ("本机绝对路径", re.compile(r"[A-Za-z]:\\+Users\\+[^\s\"']+")),
    ("本机绝对路径", re.compile(r"[A-Za-z]:\\Users\\[^\s\"']+")),
    ("本机绝对路径", re.compile(r"(?<![\w.])/(?:home|Users)/[A-Za-z0-9._-]+/")),
    # 邮箱：noreply / example 之外的一律报出来，自己判断
    ("邮箱", re.compile(
        r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    # 证件与联系号码
    ("疑似身份证号", re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")),
    ("疑似手机号", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
    ("疑似银行卡号", re.compile(r"(?<!\d)\d{16,19}(?!\d)")),
    # UUID 形态（真实站点/设备 id 常见）
    ("疑似 UUID", re.compile(
        r"\b[0-9a-fA-F]{8}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{12}\b")),
    # 常见的内网地址
    ("内网地址", re.compile(r"\b(?:10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2})\b")),
]

# 允许出现的邮箱：GitHub noreply、示例域名、你自己项目里的占位
ALLOW_MAIL = re.compile(
    r"(?:users\.noreply\.github\.com|@example\.(?:com|org|net)|@example\.cn|@test\.local)$",
    re.I)

# 允许出现的 UUID：全 0、全 f、以及明显的占位
ALLOW_UUID = re.compile(
    r"^(?:0{8}-?0{4}-?0{4}-?0{4}-?0{12}|f{8}-?f{4}-?f{4}-?f{4}-?f{12})$", re.I)

# 允许出现的号码：明显的编造值（0000/1234 结尾这类不拦，只拦最常见占位）
ALLOW_NUM = re.compile(r"^(?:1[3-9]0{9}|1[3-9]\d{9}0{4,}|0{6,})$")

TEXT_EXT = {".py", ".pyw", ".md", ".txt", ".bat", ".cmd", ".ps1", ".json",
            ".yml", ".yaml", ".ini", ".cfg", ".spec", ".js", ".html"}
SKIP_DIRS = {".git", "__pycache__", "build", "dist", "node_modules",
             "_internal", ".venv", "venv", ".idea", ".vscode"}


def iter_files(root):
    if os.path.isfile(root):
        yield root
        return
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            if os.path.splitext(name)[1].lower() in TEXT_EXT:
                yield os.path.join(base, name)


def check(label, m, line=""):
    """命中之后再看一眼是不是允许的占位，是就放过。"""
    s = m.group(0)
    if label == "本机绝对路径":
        # 文档里写 <你的用户名> / xxx / ... 这类占位，是教人怎么识别，不是真路径
        if any(ch in s for ch in "<>{}$") or "..." in s or "\u2026" in s or "xxx" in s.lower():
            return False
        # 取出用户名那一段；空或只有标点（正文里提到 "C:\Users\" 本身）不算
        seg = re.search(r"Users[\\/]+([^\\/\s\"'`]*)", s)
        user = (seg.group(1) if seg else "").strip("`。，,;:()（）")
        if not user:
            return False
        # 已知的第三方 CI 构建账户，可解释来源，不算本机
        if user.lower() in ("runneradmin", "appveyor", "travis",
                            "circleci", "vsts", "build"):
            return False
    if label == "邮箱":
        return not ALLOW_MAIL.search(s)
    if label == "疑似 UUID":
        return not ALLOW_UUID.match(s)
    if label in ("疑似手机号", "疑似银行卡号", "疑似身份证号"):
        if ALLOW_NUM.match(s):
            return False
        # 明显是测试用的顺序号 / 重复数字
        if len(set(s.replace("x", "").replace("X", ""))) <= 2:
            return False
    if label == "疑似银行卡号":
        # SHA256 / MD5 之类十六进制串里的纯数字片段，不是卡号
        i, j = m.start(), m.end()
        hexch = "0123456789abcdefABCDEF"
        before = line[i - 1] if i > 0 and line else ""
        after = line[j] if line and j < len(line) else ""
        if (before and before in hexch) or (after and after in hexch):
            return False
    return True


def scan_file(path):
    hits = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for no, line in enumerate(f, 1):
                for label, rx in RULES:
                    for m in rx.finditer(line):
                        if check(label, m, line):
                            hits.append((no, "%s: %s" % (label, m.group(0)[:60]),
                                         line.strip()[:110]))
                            break
    except OSError as e:
        hits.append((0, "读不了文件: %s" % e, ""))
    return hits


def main(argv):
    root = argv[1] if len(argv) > 1 else "."
    if not os.path.exists(root):
        print("路径不存在：%s" % root)
        return 2

    bad, scanned = 0, 0
    self_path = os.path.abspath(__file__)
    base = root if os.path.isdir(root) else os.path.dirname(os.path.abspath(root))
    for p in iter_files(root):
        if os.path.abspath(p) == self_path:
            continue          # 本文件写着这些正则，扫自己必然命中
        scanned += 1
        for no, what, line in scan_file(p):
            bad += 1
            try:
                rel = os.path.relpath(p, base)
            except Exception:
                rel = p
            print("%s:%d  %s" % (rel, no, what))
            if line:
                print("            %s" % line)

    print()
    if bad:
        print("敏感信息扫描：发现 %d 处，已扫 %d 个文件。禁止提交 / 禁止打包。" % (bad, scanned))
        return 1
    print("敏感信息扫描通过：已扫 %d 个文件，未发现本机路径 / 真实邮箱 / 证件号码 / 真实 UUID。"
          % scanned)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
