#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把本地更新后的中国大陆 IPTV 播放列表自动推送到 Gitee。

凭据来源（按优先级）：
  1. 环境变量 GITEE_REPO_URL / GITEE_USERNAME / GITEE_TOKEN / GITEE_BRANCH（适合 Gitee Go 流水线）
  2. 同目录 gitee.local.json（适合 Windows 本机计划任务，已加入 .gitignore）

令牌只出现在临时 push 命令中，不会写入 .git/config 或仓库文件。
"""

import argparse
import datetime
import json
import os
import subprocess
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOCAL_CONF = os.path.join(BASE_DIR, "gitee.local.json")


def run(cmd, hide_token=""):
    p = subprocess.run(cmd, cwd=BASE_DIR, capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = (p.stdout or "") + (p.stderr or "")
    if hide_token:
        out = out.replace(hide_token, "***")
    if out.strip():
        print(out.strip())
    return p.returncode, out


def load_conf():
    conf = {
        "repo_url": os.environ.get("GITEE_REPO_URL", "").strip(),
        "username": os.environ.get("GITEE_USERNAME", "").strip(),
        "token": os.environ.get("GITEE_TOKEN", "").strip(),
        "branch": os.environ.get("GITEE_BRANCH", "master").strip() or "master",
    }
    if not (conf["repo_url"] and conf["token"]) and os.path.isfile(LOCAL_CONF):
        with open(LOCAL_CONF, encoding="utf-8") as f:
            local = json.load(f)
        for k in ("repo_url", "username", "token", "branch"):
            if not conf.get(k) and local.get(k):
                conf[k] = str(local[k]).strip()
    return conf


def auth_url(repo_url, username, token):
    # https://gitee.com/<owner>/<repo>.git -> https://<user>:<token>@gitee.com/<owner>/<repo>.git
    if "://" not in repo_url:
        repo_url = "https://" + repo_url
    head, rest = repo_url.split("://", 1)
    if "@" in rest.split("/", 1)[0]:
        rest = rest.split("/", 1)[1]
    user = username or "oauth2"
    return f"{head}://{user}:{token}@{rest}"


def configure(repo_url, username, token, branch="master"):
    if not repo_url or not token:
        print("仓库地址和私人令牌不能为空")
        return 2
    conf = {"repo_url": repo_url.strip(), "username": username.strip(), "token": token.strip(), "branch": branch}
    with open(LOCAL_CONF, "w", encoding="utf-8") as f:
        json.dump(conf, f, ensure_ascii=False, indent=2)
    try:
        os.chmod(LOCAL_CONF, 0o600)
    except OSError:
        pass
    print("已保存本地配置：" + LOCAL_CONF)
    print("该文件已加入 .gitignore，不会被推送到 Gitee。")
    return 0


def main():
    ap = argparse.ArgumentParser(description="推送 IPTV 播放列表到 Gitee")
    ap.add_argument("--configure", nargs=3, metavar=("REPO_URL", "USERNAME", "TOKEN"),
                    help="写入本地 gitee.local.json")
    ap.add_argument("--branch", default="master")
    ap.add_argument("--dry-run", action="store_true", help="只检查状态，不推送")
    args = ap.parse_args()

    if args.configure:
        return configure(*args.configure, branch=args.branch)

    conf = load_conf()
    if not conf["repo_url"] or not conf["token"]:
        print("[跳过] 尚未配置 Gitee 推送。运行 windows\\配置Gitee推送.bat 即可一次性配置。")
        return 0

    repo_url = conf["repo_url"]
    token = conf["token"]
    branch = conf["branch"]
    clean_url = repo_url
    if "://" in clean_url:
        head, rest = clean_url.split("://", 1)
        if "@" in rest.split("/", 1)[0]:
            clean_url = head + "://" + rest.split("/", 1)[1]

    if not os.path.isdir(os.path.join(BASE_DIR, ".git")):
        print("首次使用，初始化本地 Git 仓库...")
        rc, _ = run(["git", "init", "-b", branch], token)
        if rc != 0:
            rc, _ = run(["git", "init"], token)
    run(["git", "config", "user.name", conf["username"] or "iptv-bot"], token)
    run(["git", "config", "user.email", (conf["username"] or "iptv-bot") + "@users.noreply.gitee.com"], token)
    run(["git", "remote", "remove", "origin"], token)
    run(["git", "remote", "add", "origin", clean_url], token)
    run(["git", "config", "core.autocrlf", "false"], token)

    run(["git", "add", "-A"], token)
    rc, out = run(["git", "status", "--porcelain"], token)
    if not out.strip():
        print("内容无变化，跳过推送。")
        return 0

    if args.dry_run:
        print("dry-run：检测到以上待提交变更。")
        return 0

    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    rc, _ = run(["git", "commit", "-m", "daily update " + stamp], token)
    if rc != 0:
        print("提交失败，跳过推送。")
        return rc

    print("正在推送到 Gitee ...")
    rc, _ = run(["git", "push", auth_url(repo_url, conf["username"], token), "HEAD:" + branch], token)
    if rc == 0:
        print("[成功] 已推送到 Gitee：" + clean_url)
        print("订阅地址：", clean_url.replace(".git", "/raw/" + branch + "/output/china.m3u"))
    else:
        print("[失败] 推送失败，请检查仓库地址、私人令牌（需勾选 projects 权限）或网络。")
    return rc


if __name__ == "__main__":
    sys.exit(main())
