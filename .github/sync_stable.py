"""Sync only signed public metadata. No installer or mod files are downloaded."""
import base64
import html
import json
import re
import subprocess
import tempfile
import urllib.request
from pathlib import Path

SITE = "https://88.210.11.121/dumod/"
REPO = "dYGamma/dumod-app"
KEY = Path(__file__).with_name("stable-public.pem").resolve()
START, END = "<!-- stable:start -->", "<!-- stable:end -->"
VERSION = r"(?:0|[1-9][0-9]{0,3})(?:\.(?:0|[1-9][0-9]{0,3})){2}"
GAME = r"[0-9]+(?:\.[0-9]+){3}"
LABEL = r'<p align="center">dumod (' + VERSION + r') · Бесплатно для «Мира танков» (' + GAME + r')</p>'


def rank(version):
    if not re.fullmatch(VERSION, version):
        raise ValueError("Expected a stable version")
    return tuple(map(int, version.split(".")))


def parse_feed(data):
    if len(data) > 32768:
        raise ValueError("Oversized feed")
    signature, payload = data.split(b"\n", 1)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "signature"
        path.write_bytes(base64.b64decode(signature, validate=True))
        subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(KEY),
                        "-signature", str(path)], input=payload, check=True)
    magic, channel, version, game, size, digest, notes = payload.decode().split("\n", 6)
    if magic != "dumod-v1" or channel != "stable":
        raise ValueError("Unexpected feed")
    if version == "none":
        return None
    rank(version)
    if not (re.fullmatch(GAME, game) and re.fullmatch("[0-9]+", size)
            and 0 < int(size) <= 67108864 and re.fullmatch("[0-9a-f]{64}", digest)
            and notes.strip() and len(notes) <= 4000):
        raise ValueError("Incomplete release")
    # Notes are plain text. Never interpret them as commands or Markdown.
    notes = html.escape(notes.strip(), quote=False).replace("@", "&#64;")
    notes = re.sub(r"([\\\[\]()*_#|~\x60!])", r"\\\1", notes)
    return version, game, "\n".join(line.strip() for line in notes.splitlines())


def read_feed():
    url = SITE + "v1/stable/feed.txt"
    with urllib.request.urlopen(url, timeout=25) as response:
        if response.status != 200 or response.url != url:
            raise ValueError("Unexpected feed location")
        return parse_feed(response.read(32769))


def render(text, version, game, notes):
    before, rest = text.split(START)
    block, after = rest.split(END)
    (_, previous_game), = re.findall(LABEL, block)
    if previous_game != game:
        if after.count(previous_game) != 3:
            raise ValueError("Review compatibility and rollback paths in README")
        after = after.replace(previous_game, game)
    return f'''{before}{START}
<p align="center">dumod {version} · Бесплатно для «Мира танков» {game}</p>

**Что изменилось в {version}**

{notes}

[Подробнее о выпуске](https://github.com/{REPO}/releases/tag/v{version})
{END}{after}'''


def git(*args):
    return subprocess.check_output(["git", *args]).decode().strip()


def latest():
    raw = subprocess.check_output(["gh", "api", f"repos/{REPO}/releases/latest"])
    tag = json.loads(raw)["tag_name"]
    if not tag.startswith("v"):
        raise ValueError("Unexpected latest tag")
    return tag[1:]


def release_body(game, notes):
    return f"""{notes}

[Скачать dumod для Windows]({SITE}) после входа в аккаунт. Версия клиента «Мира танков» {game}.

Если dumod уже установлен, закройте игру и нажмите на номер обновления в шапке приложения.

Отдельные моды могут нарушать правила игры и привести к блокировке аккаунта.

В архивах «Source code» ниже лежит только страница программы."""


def release(version, game, notes):
    subprocess.run(["gh", "release", "create", "v" + version, "--repo", REPO,
                    "--verify-tag", "--latest", "--title", "dumod " + version,
                    "--notes-file", "-"], input=release_body(game, notes).encode(), check=True)


def sync(feed, published, create_release):
    if not feed:
        print("No stable release")
        return
    version, game, notes = feed
    tag = "v" + version
    path = Path("README.md")
    text = path.read_text(encoding="utf-8")
    (current, client), = re.findall(LABEL, text)
    if rank(version) < max(rank(current), rank(published)):
        print("Older stable feed, preserving published history")
        return
    if current == version and client != game:
        raise ValueError("Client version changed without a new release")
    tagged = bool(git("tag", "--list", tag))
    if tagged:
        original = git("show", f"refs/tags/{tag}:README.md")
        if re.findall(LABEL, original) != [(version, game)]:
            raise ValueError("Tag does not match the stable announcement")
    if published == version and tagged and current == version:
        print(f"{tag} already published")
        return
    if published == version and not tagged:
        raise ValueError("Published tag is missing")
    if git("status", "--porcelain", "--untracked-files=no"):
        raise ValueError("Expected a clean checkout")
    if current != version:
        path.write_text(render(text, version, game, notes), encoding="utf-8")
        git("-c", "user.name=github-actions[bot]", "-c",
            "user.email=41898282+github-actions[bot]@users.noreply.github.com",
            "commit", "-m", "Update dumod " + version, "--", "README.md")
    # Push both refs atomically. Never force-push or move a published tag.
    if not tagged:
        git("tag", tag, "HEAD")
    if current != version or not tagged:
        refs = ["HEAD:refs/heads/main"]
        if not tagged:
            refs.append("refs/tags/" + tag)
        git("push", "--atomic", "origin", *refs)
    if published != version:
        create_release(version, game, notes)
    print(f"Published {tag}")


if __name__ == "__main__":
    sync(read_feed(), latest(), release)
