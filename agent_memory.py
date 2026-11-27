# agent-memory: a few notes that survive into the next chat.
# the editor starts it. stdio mcp. notes stay in .agent-memory/notes.jsonl.
# no port, no account, no call out.
#
#   py -3 agent_memory.py setup cursor --write
#   py -3 agent_memory.py save "do not touch the payments folder" --tag payments
#   py -3 agent_memory.py search payments

import json
import os
import re
import secrets
import stat
import sys
from datetime import datetime
from pathlib import Path

VER = "1.0.2"

MAX_CHARS = 2000
MAX_NOTES = 500
SEARCH_CAP = 8
LIST_DEFAULT = 20
TAG_MAX = 40
# a Content-Length of -1 used to read the rest of stdin. cap the frame
MAX_FRAME = 2_000_000

HERE = Path(__file__).resolve()

# bare "sk-" is not a key. a real one has a digit in the run after it.
GH_RE = re.compile(r"(?<![A-Za-z0-9])ghp_[A-Za-z0-9]{8,}")
PAT_RE = re.compile(r"(?<![A-Za-z0-9])github_pat_[A-Za-z0-9_]{8,}")
SK_RE = re.compile(
    r"(?<![A-Za-z0-9])sk-(?=[A-Za-z0-9_\-]*\d)[A-Za-z0-9][A-Za-z0-9_\-]{7,}"
)
ENV_RE = re.compile(
    r"(?im)^[ \t]*(?:export[ \t]+)?"
    r"[A-Za-z_]*(?:token|password|passwd|secret)[A-Za-z0-9_]*"
    r"[ \t]*=[ \t]*\S"
)

INSTRUCTIONS = (
    "Local notes for this project, file .agent-memory/notes.jsonl, nothing is uploaded. "
    "memory_save a fact the next chat would otherwise be told again: a folder to leave alone, "
    "the test command, why yesterday's bug happened. Short. "
    "memory_search or memory_list before you re-ask something this repo may already know. "
    "memory_forget when a note is wrong. "
    "Do not save tokens, passwords, or .env lines."
)

HELP = """\
agent-memory keeps short notes for the next chat in this project.
They sit in .agent-memory/notes.jsonl. Nothing leaves the machine.

on windows `python` is the store stub and sits there. use py -3.

  py -3 agent_memory.py save "do not touch the payments folder" --tag payments
  py -3 agent_memory.py search payments
  py -3 agent_memory.py list
  py -3 agent_memory.py forget <id>

the editor is the normal way in. it starts mcp, you don't:
  py -3 agent_memory.py setup
  py -3 agent_memory.py setup cursor --write
  py -3 agent_memory.py setup vscode --write
  py -3 agent_memory.py setup claude --write
  py -3 agent_memory.py setup claude-desktop --write
  py -3 agent_memory.py setup codex --write
"""


class GiveUp(Exception):
    pass


def fix_stdio():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            # newline=\n so a piped reply is not \r\n. one client split on \n and json.loads died
            stream.reconfigure(encoding="utf-8", errors="replace", newline="\n")


def launcher():
    # C:\Windows\System32\python is the store stub. an editor launched it and the chat just waited
    if os.name == "nt":
        return ["py", "-3"]
    return [sys.executable]


def now_stamp():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def new_id(used):
    # return str(int(time.time()))  # two saves in the same second got the same id
    for _ in range(8):
        nid = secrets.token_hex(4)
        if nid not in used:
            return nid
    raise GiveUp("couldn't mint an id, the file looks messy")


def secret_in(text):
    if GH_RE.search(text) or PAT_RE.search(text) or SK_RE.search(text):
        return "looks like a token, not saved"
    if ENV_RE.search(text):
        return "looks like a .env line, not saved"
    return ""


def clean_tag(tag):
    if tag is None or tag == "":
        return ""
    if not isinstance(tag, str):
        raise GiveUp("tag has to be a string")
    # tag = tag.lower()  # "Payments" and "payments" became two piles. search already folds case
    tag = " ".join(tag.split())
    if len(tag) > TAG_MAX:
        raise GiveUp("tag is too long")
    return tag


def words_of(query):
    if not isinstance(query, str):
        raise GiveUp("query has to be a string")
    words = []
    for part in query.lower().split():
        # “payments” from a chat paste missed. the curly quotes stayed glued on
        # part = part.strip(".,;:!?\"'`()[]{}“”«»„")  # ‘payments’ still missed
        part = part.strip(".,;:!?\"'`()[]{}“”«»„‘’")
        if part:
            words.append(part)
    return words


def has_word(hay, word):
    # return word in hay  # "pay" hit "payments", "lock" hit "clock"
    return re.search(r"(?<!\w)" + re.escape(word) + r"(?!\w)", hay) is not None


def settle_root(path):
    base = Path.cwd().resolve()
    if path is None:
        return base
    if not isinstance(path, str):
        path = str(path)
    path = path.strip()
    if not path:
        return base
    raw = Path(path)
    candidate = raw if raw.is_absolute() else base / raw
    try:
        got = candidate.resolve()
    except OSError as err:
        raise GiveUp("can't use that path: %s" % err)
    # a link inside the repo that points at another drive. resolve() would follow it. don't.
    if got != base and base not in got.parents:
        raise GiveUp("that path is outside this project")
    if not got.exists():
        raise GiveUp("folder not found: %s" % path)
    if not got.is_dir():
        got = got.parent
        if got != base and base not in got.parents:
            raise GiveUp("that path is outside this project")
    # passing notes.jsonl, or the .agent-memory folder, nested a second store in the first
    if got.name == ".agent-memory" and got != base:
        got = got.parent
    return got


def notes_path(root):
    return root / ".agent-memory" / "notes.jsonl"


def is_reparse(path):
    # path.is_symlink()  # a windows junction said False, and the note landed in src/
    try:
        if path.is_symlink():
            return True
        st = path.lstat()
    except OSError:
        return False
    flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return bool(flag and (getattr(st, "st_file_attributes", 0) & flag))


def check_notes_dir(root):
    # a junction named .agent-memory pointed at another folder.
    # resolve() followed it and the note landed outside the project.
    # the same junction pointed at src/ wrote notes.jsonl over a file that was already there.
    folder = root / ".agent-memory"
    if is_reparse(folder):
        raise GiveUp("notes folder is a link, not following it")
    if folder.exists() and not folder.is_dir():
        raise GiveUp(".agent-memory is a file, not a folder")
    try:
        if folder.exists():
            got = folder.resolve()
            if got != root and root not in got.parents:
                raise GiveUp("notes folder points outside this project")
        notes = folder / "notes.jsonl"
        if is_reparse(notes):
            raise GiveUp("notes file is a link, not following it")
        if notes.exists() or notes.is_symlink():
            got = notes.resolve()
            if root not in got.parents:
                raise GiveUp("notes file points outside this project")
    except OSError as err:
        raise GiveUp("can't use the notes folder: %s" % err)


def slurp(path):
    # open(..., encoding="utf-8")  # notepad utf-16, and a utf-8 bom, both blew up
    try:
        raw = path.read_bytes()
    except OSError as err:
        raise GiveUp("can't read %s: %s" % (path.name, err))
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16"), "utf-16"
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig"), "utf-8-sig"
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        raise GiveUp("can't read %s, encoding isn't utf-8" % path.name)


def note_lines(raw, path):
    # text, _enc = slurp(path)  # one \xff and the whole file was unreadable
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            text = raw.decode("utf-16")
        except UnicodeDecodeError:
            raise GiveUp("can't read %s, the encoding is broken" % path.name)
        return [("text", line) for line in text.splitlines()]
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    out = []
    for line in raw.splitlines():
        try:
            out.append(("text", line.decode("utf-8")))
        except UnicodeDecodeError:
            out.append(("bytes", line))
    return out


def read_bag(path):
    if not path.exists():
        return []
    if path.is_dir():
        raise GiveUp("notes file is a folder: %s" % path)
    try:
        raw = path.read_bytes()
    except OSError as err:
        raise GiveUp("can't read %s: %s" % (path.name, err))
    bag = []
    for i, (kind, line) in enumerate(note_lines(raw, path), 1):
        if kind == "bytes":
            sys.stderr.write("skipped bad line %s in %s\n" % (i, path))
            bag.append(("bytes", line))
            continue
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            sys.stderr.write("skipped bad line %s in %s\n" % (i, path))
            # keep the line. the next save used to throw it away
            bag.append(("raw", line))
            continue
        if not isinstance(row, dict) or row.get("id") is None or "text" not in row:
            sys.stderr.write("skipped odd line %s in %s\n" % (i, path))
            bag.append(("raw", line))
            continue
        nid = str(row.get("id")).strip()
        if not nid:
            bag.append(("raw", line))
            continue
        row["id"] = nid
        if not isinstance(row.get("text"), str):
            row["text"] = "" if row.get("text") is None else str(row["text"])
        if row.get("tag") is None:
            row["tag"] = ""
        elif not isinstance(row.get("tag"), str):
            row["tag"] = str(row["tag"])
        # created was a number once. sort compared int and str and died
        if row.get("created") is None:
            row["created"] = ""
        elif not isinstance(row.get("created"), str):
            row["created"] = str(row["created"])
        bag.append(("row", row))
    return bag


def load_notes(path):
    return [row for kind, row in read_bag(path) if kind == "row"]


def replace_file(tmp, path):
    # os.replace(tmp, path)
    # a search still had the file open. windows said access denied and the save was lost
    import time
    delay = 0.02
    last = None
    for attempt in range(6):
        try:
            os.replace(tmp, path)
            return
        except OSError as err:
            last = err
            sharing = getattr(err, "winerror", None) in (5, 32) or err.errno in (13, 16)
            if not sharing or attempt == 5:
                raise
            time.sleep(delay)
            delay *= 2
    raise last


def dump_bytes(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    # path.write_text(text)  # kill -9 left a half line, next search threw
    try:
        with tmp.open("wb") as fh:
            fh.write(data)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        replace_file(tmp, path)
    except OSError as err:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise GiveUp("can't write notes: %s" % err)


def dump_text(path, text):
    # open(..., newline="\n")  # text mode still rewrote \n on windows. the bytes don't
    dump_bytes(path, text.encode("utf-8"))


def dump_notes(path, rows):
    dump_text(path, "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))


def dump_bag(path, bag):
    parts = []
    for kind, item in bag:
        if kind == "bytes":
            parts.append(item + b"\n")
        elif kind == "raw":
            parts.append((item + "\n").encode("utf-8"))
        else:
            parts.append((json.dumps(item, ensure_ascii=False) + "\n").encode("utf-8"))
    dump_bytes(path, b"".join(parts))


class NoteLock:
    def __init__(self, folder):
        self.fh = None
        self.nt = os.name == "nt"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            self.fh = open(folder / ".lock", "a+b")
            self.fh.seek(0, os.SEEK_END)
            if self.fh.tell() == 0:
                self.fh.write(b"0")
                self.fh.flush()
            self.fh.seek(0)
            if self.nt:
                import msvcrt
                # waited. two chats saving at once had interleaved a line before this
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX)
        except OSError as err:
            if self.fh is not None:
                self.fh.close()
                self.fh = None
            raise GiveUp("can't lock notes: %s" % err)

    def release(self):
        if self.fh is None:
            return
        try:
            if self.nt:
                import msvcrt
                self.fh.seek(0)
                try:
                    msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                import fcntl
                fcntl.flock(self.fh.fileno(), fcntl.LOCK_UN)
        finally:
            self.fh.close()
            self.fh = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.release()
        return False


def touch_gitignore(root):
    # setup --write was going to be the only caller.
    # then a note got committed because nobody ran setup. same check on save.
    gi = Path(root) / ".gitignore"
    needle = ".agent-memory/"
    try:
        if gi.exists():
            raw, enc = slurp(gi)
            for line in raw.splitlines():
                if line.strip() in (needle, ".agent-memory", "/.agent-memory/"):
                    return False
            nl = "\r\n" if "\r\n" in raw else "\n"
            extra = needle
            if raw and not raw.endswith(("\n", "\r")):
                extra = nl + extra
            extra += nl
            # appending utf-8 onto a utf-16 gitignore made a file git would not read
            # gi.write_text(raw + extra, encoding=enc)  # \r\n became \r\r\n
            gi.write_bytes((raw + extra).encode(enc))
            return True
        gi.write_text(needle + "\n", encoding="utf-8", newline="\n")
        return True
    except (OSError, GiveUp, UnicodeDecodeError, UnicodeEncodeError) as err:
        sys.stderr.write("couldn't update .gitignore: %s\n" % err)
        return False


def order_new_first(rows):
    tagged = list(enumerate(rows))
    tagged.sort(key=lambda pair: (pair[1].get("created") or "", pair[0]), reverse=True)
    return [row for _, row in tagged]


def show_notes(rows, empty):
    if not rows:
        return empty
    chunks = []
    for row in rows:
        head = "%s  %s" % (row.get("id") or "?", row.get("created") or "")
        tag = row.get("tag") or ""
        if tag:
            head += "  #%s" % tag
        chunks.append(head + "\n" + (row.get("text") or ""))
    return "\n\n".join(chunks)


def save_note(text, tag="", root=None):
    if not isinstance(text, str):
        raise GiveUp("text has to be a string")
    # text = " ".join(text.split())  # ate the line break in a two-step repro
    text = text.strip()
    if not text:
        raise GiveUp("text is empty")
    # the tag is the same file. a token parked there used to get through
    if isinstance(tag, str):
        bad = secret_in(tag)
        if bad:
            raise GiveUp(bad)
    tag = clean_tag(tag)
    why = secret_in(text)
    if why:
        raise GiveUp(why)
    cut = False
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS]
        cut = True
    # if any(r.get("text") == text for r in rows): return "already there"
    # the second chat saved the same warning and it looked like the save failed
    root = settle_root(root)
    check_notes_dir(root)
    path = notes_path(root)
    with NoteLock(path.parent):
        check_notes_dir(root)
        bag = read_bag(path)
        rows = [row for kind, row in bag if kind == "row"]
        if len(rows) >= MAX_NOTES:
            raise GiveUp("already %s notes here. forget one, then save" % MAX_NOTES)
        used = {r.get("id") for r in rows}
        nid = new_id(used)
        bag.append(("row", {
            "id": nid,
            "text": text,
            "tag": tag,
            "created": now_stamp(),
        }))
        dump_bag(path, bag)
    touch_gitignore(root)
    msg = "saved %s" % nid
    if tag:
        msg += "\ntag: %s" % tag
    if cut:
        msg += "\ncut to %s characters" % MAX_CHARS
    return msg


def locked_rows(root):
    # search didn't take the lock, and os.replace lost the race on windows
    check_notes_dir(root)
    folder = root / ".agent-memory"
    if not folder.exists():
        return []
    with NoteLock(folder):
        check_notes_dir(root)
        return load_notes(notes_path(root))


def search_notes(query, root=None):
    words = words_of(query)
    if not words:
        raise GiveUp("query is empty")
    root = settle_root(root)
    rows = locked_rows(root)
    hit = []
    for row in rows:
        hay = ((row.get("text") or "") + "\n" + (row.get("tag") or "")).lower()
        # if any(has_word(hay, w) for w in words):
        # "payments lock" matched a note that only said payments. want every word
        if all(has_word(hay, w) for w in words):
            hit.append(row)
    hit = order_new_first(hit)[:SEARCH_CAP]
    return show_notes(hit, "no notes matched")


def parse_limit(value, default):
    if value is None or value == "":
        return default
    # int(True) is 1. a json true used to come back as a single note
    if isinstance(value, bool):
        raise GiveUp("limit has to be a number")
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise GiveUp("limit has to be a number")
    if n < 1:
        raise GiveUp("limit has to be at least 1")
    return n


def list_notes(limit=None, root=None):
    n = parse_limit(limit, LIST_DEFAULT)
    root = settle_root(root)
    rows = order_new_first(locked_rows(root))[:n]
    return show_notes(rows, "no notes yet")


def forget_note(nid, root=None):
    if nid is None:
        raise GiveUp("id is required")
    if not isinstance(nid, str):
        nid = str(nid)
    # nid = nid.strip()  # pasting the whole search line, id plus the date, never matched
    nid = nid.strip().split()[0] if nid.strip() else ""
    if not nid:
        raise GiveUp("id is required")
    root = settle_root(root)
    check_notes_dir(root)
    path = notes_path(root)
    if not path.exists():
        raise GiveUp("no note with id %s" % nid)
    with NoteLock(path.parent):
        check_notes_dir(root)
        bag = read_bag(path)
        exact = [
            i for i, (kind, row) in enumerate(bag)
            if kind == "row" and str(row.get("id")) == nid
        ]
        if exact:
            drop = set(exact)
        else:
            # id was saved as 123, or the user typed the hex in caps
            # drop = every row whose id folded the same. "ABC" deleted AbC and abc
            folded = [
                i for i, (kind, row) in enumerate(bag)
                if kind == "row" and str(row.get("id")).lower() == nid.lower()
            ]
            if len(folded) > 1:
                raise GiveUp("several notes match that id, pass the exact one")
            drop = set(folded)
        if not drop:
            raise GiveUp("no note with id %s" % nid)
        kept = [item for i, item in enumerate(bag) if i not in drop]
        dump_bag(path, kept)
    return "forgot %s" % nid


# --- mcp ---
# stdout is json only. debug goes to stderr.
# one client sends one json line. an older client sent Content-Length like lsp, still handled.

def tool_text(text, is_error=False):
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def as_args(args):
    if isinstance(args, str):
        # one client sent the object already stringified
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            return {}
    if not isinstance(args, dict):
        return {}
    return args


def call_tool(name, args):
    args = as_args(args)
    folder = args.get("path")
    try:
        if name == "memory_save":
            return tool_text(save_note(args.get("text"), args.get("tag") or "", folder))
        if name == "memory_search":
            return tool_text(search_notes(args.get("query") or "", folder))
        if name == "memory_list":
            return tool_text(list_notes(args.get("limit"), folder))
        if name == "memory_forget":
            return tool_text(forget_note(args.get("id"), folder))
    except GiveUp as err:
        return tool_text(str(err), True)
    except Exception as err:
        sys.stderr.write("tool %s blew up: %s\n" % (name, err))
        return tool_text("save failed" if name == "memory_save" else str(err), True)
    return tool_text("no such tool: %s" % name, True)


TOOLS = [
    {
        "name": "memory_save",
        "description": (
            "Store one note for later chats in this project. "
            "Refuses tokens and .env secrets. Returns the id."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "The note. One fact."},
                "tag": {"type": "string", "description": "Short word, like payments or tests. Optional."},
                "path": {"type": "string", "description": "Folder inside this project. Usually omit."},
            },
            "required": ["text"],
        },
    },
    {
        "name": "memory_search",
        "description": "Find notes by words in the text or the tag. At most 8, newest first.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "path": {"type": "string", "description": "Folder inside this project. Usually omit."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "memory_list",
        "description": "Latest notes. 20 if you don't pass a limit.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "description": "How many. Default 20."},
                "path": {"type": "string", "description": "Folder inside this project. Usually omit."},
            },
        },
    },
    {
        "name": "memory_forget",
        "description": "Delete one note by id. A missing id is an error, not a crash.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "path": {"type": "string", "description": "Folder inside this project. Usually omit."},
            },
            "required": ["id"],
        },
    },
]


def mcp_reply(msg):
    method = msg.get("method", "")
    mid = msg.get("id")
    if method == "initialize":
        ver = (msg.get("params") or {}).get("protocolVersion") or "2024-11-05"
        return {
            "jsonrpc": "2.0",
            "id": mid,
            "result": {
                "protocolVersion": ver,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "agent-memory", "version": VER},
                "instructions": INSTRUCTIONS,
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    # vscode and claude ask. answering -32601 made the server look dead
    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"prompts": []}}
    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"resources": []}}
    if method == "resources/templates/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"resourceTemplates": []}}
    if method == "logging/setLevel":
        if mid is None:
            return None
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = msg.get("params") or {}
        return {
            "jsonrpc": "2.0",
            "id": mid,
            "result": call_tool(params.get("name"), params.get("arguments")),
        }
    if mid is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": mid,
        "error": {"code": -32601, "message": "not implemented: %s" % method},
    }


def write_mcp(obj):
    raw = json.dumps(obj, ensure_ascii=False).encode("utf-8") + b"\n"
    # sys.stdout.write(json.dumps(obj) + "\n")
    # text mode on windows turned that into \r\n. the client split on \n and the parse failed
    sys.stdout.buffer.write(raw)
    sys.stdout.buffer.flush()


def read_framed(first_line, stream):
    try:
        n = int(first_line.split(b":", 1)[1].strip())
    except ValueError:
        return ""
    # stream.read(n)  # n was -1 once. read(-1) ate every message after the header
    if n < 0 or n > MAX_FRAME:
        sys.stderr.write("bad Content-Length %s, skipped\n" % n)
        return ""
    while True:
        extra = stream.readline()
        if extra == b"" or extra.strip() == b"":
            break
    return stream.read(n).decode("utf-8", "replace")


def mcp_loop():
    stream = sys.stdin.buffer
    while True:
        line = stream.readline()
        if line == b"":
            return
        if line.lower().startswith(b"content-length:"):
            raw = read_framed(line, stream)
        else:
            raw = line.strip().decode("utf-8", "replace")
            if not raw:
                continue
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            sys.stderr.write("bad json, skipped the line\n")
            continue
        if not isinstance(msg, dict):
            sys.stderr.write("mcp message was not an object, skipped\n")
            continue
        ans = mcp_reply(msg)
        if ans is not None:
            write_mcp(ans)


def snippet(kind):
    cmd = launcher()
    script = str(HERE)
    if kind == "vscode":
        return {
            "servers": {
                "agent-memory": {
                    "type": "stdio",
                    "command": cmd[0],
                    "args": [*cmd[1:], script, "mcp"],
                }
            }
        }
    return {
        "mcpServers": {
            "agent-memory": {
                "command": cmd[0],
                "args": [*cmd[1:], script, "mcp"],
            }
        }
    }


def codex_text():
    cmd = launcher()
    # backslashes in a toml string on windows. forward slashes, python is fine with them
    script = str(HERE).replace("\\", "/")
    args = [*cmd[1:], script, "mcp"]
    quoted = ", ".join('"%s"' % a.replace("\\", "/") for a in args)
    return "[mcp_servers.agent-memory]\ncommand = \"%s\"\nargs = [%s]\n" % (cmd[0], quoted)


def config_path(kind):
    home = Path.home()
    if kind == "cursor":
        return home / ".cursor" / "mcp.json"
    if kind == "vscode":
        return Path.cwd() / ".vscode" / "mcp.json"
    if kind == "claude":
        return Path.cwd() / ".mcp.json"
    if kind == "claude-desktop":
        appdata = os.environ.get("APPDATA") or str(home / "AppData" / "Roaming")
        return Path(appdata) / "Claude" / "claude_desktop_config.json"
    if kind == "codex":
        return home / ".codex" / "config.toml"
    raise GiveUp(
        "unknown target: %s. use cursor, vscode, claude, claude-desktop, codex" % kind
    )


def codex_table_line(line):
    s = line.strip()
    for head in ("[mcp_servers.agent-memory]", '[mcp_servers."agent-memory"]'):
        if s == head or s.startswith(head + " ") or s.startswith(head + "#") or s.startswith(head + "\t"):
            return True
    return False


def write_config(path, text):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # path.write_text(text, encoding="utf-8")  # a crlf toml came back with \r\r\n
        path.write_bytes(text.encode("utf-8"))
    except OSError as err:
        raise GiveUp("can't write %s: %s" % (path, err))


def merge_codex(path, block):
    old = ""
    if path.exists():
        old, _enc = slurp(path)
    lines = old.splitlines(keepends=True)
    start = None
    for i, line in enumerate(lines):
        if codex_table_line(line):
            start = i
            break
    piece = block if block.endswith("\n") else block + "\n"
    if start is None:
        # if "[mcp_servers.agent-memory]" in old: return False
        # a comment that mentioned the name counted as already installed
        extra = piece
        if old and not old.endswith("\n"):
            extra = "\n" + extra
        if old and not old.endswith("\n\n"):
            extra = "\n" + extra
        write_config(path, old + extra)
        return "added"
    end = len(lines)
    for j in range(start + 1, len(lines)):
        stripped = lines[j].lstrip()
        if stripped.startswith("[") and "]" in stripped:
            end = j
            break
    write_config(path, "".join(lines[:start]) + piece + "".join(lines[end:]))
    return "updated"


def strip_jsonc(text):
    # mcp.json gets a comment the moment someone edits it by hand
    out = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c == '"':
            out.append(c)
            i += 1
            while i < n:
                out.append(text[i])
                if text[i] == "\\" and i + 1 < n:
                    i += 1
                    out.append(text[i])
                    i += 1
                    continue
                if text[i] == '"':
                    i += 1
                    break
                i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] not in "\r\n":
                i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i = min(n, i + 2)
            continue
        out.append(c)
        i += 1
    s = "".join(out)
    prev = None
    while prev != s:
        prev = s
        s = re.sub(r",(\s*[}\]])", r"\1", s)
    return s


def loose_json(text):
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        cleaned = strip_jsonc(text)
    return json.loads(cleaned)


def merge_json(path, fresh):
    data = {}
    if path.exists():
        text, _enc = slurp(path)
        if text.strip():
            try:
                # json.loads(path.read_text(encoding="utf-8"))
                # empty file, and notepad's bom, both came out as "broken json"
                # data = json.loads(text)  # a // comment, or a trailing comma, same refusal
                data = loose_json(text)
            except json.JSONDecodeError:
                raise GiveUp("%s is broken json, fix it yourself, I won't touch it" % path)
            if not isinstance(data, dict):
                raise GiveUp("%s is not a json object" % path)
    # fresh blob used to replace the file. wiped a server that was already there
    for key, val in fresh.items():
        if isinstance(val, dict):
            slot = data.get(key)
            if not isinstance(slot, dict):
                slot = {}
            slot.update(val)
            data[key] = slot
        else:
            data[key] = val
    write_config(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def setup(kind, write):
    kind = (kind or "cursor").strip().lower()
    if kind == "codex":
        text = codex_text()
        where = config_path(kind)
        if not write:
            sys.stdout.write(text)
            sys.stdout.flush()
            sys.stderr.write("\nthis is for codex. the file usually lives at: %s\n" % where)
            sys.stderr.write("to append it, add --write. an existing agent-memory block is replaced, not duplicated\n")
            return
        status = merge_codex(where, text)
        if status == "updated":
            sys.stderr.write("updated agent-memory in %s\n" % where)
        else:
            sys.stderr.write("added agent-memory to %s\n" % where)
        touch_gitignore(Path.cwd())
        sys.stderr.write("restart codex, it does not always pick the config up live\n")
        return
    body = snippet(kind)
    text = json.dumps(body, ensure_ascii=False, indent=2)
    if not write:
        sys.stdout.write(text + "\n")
        sys.stdout.flush()
        where = config_path(kind)
        sys.stderr.write("\nthis is for %s. the file usually lives at: %s\n" % (kind, where))
        sys.stderr.write("to merge it in with the other servers, add --write\n")
        return
    path = config_path(kind)
    merge_json(path, body)
    touch_gitignore(Path.cwd())
    sys.stderr.write("added agent-memory to %s\n" % path)
    sys.stderr.write("restart the editor. it starts the process itself, you don't run mcp by hand\n")


def parse_save(argv):
    tag = ""
    bits = []
    i = 0
    while i < len(argv):
        if argv[i] == "--tag":
            if i + 1 >= len(argv):
                raise GiveUp("save --tag needs a word")
            tag = argv[i + 1]
            i += 2
            continue
        # --tag=payments used to land in the note, tag stayed empty
        if argv[i].startswith("--tag="):
            tag = argv[i][6:]
            if not tag.strip():
                raise GiveUp("save --tag needs a word")
            i += 1
            continue
        bits.append(argv[i])
        i += 1
    if not bits:
        raise GiveUp('save needs the note. save "do not touch the payments folder" --tag payments')
    return " ".join(bits), tag


def emit(text):
    sys.stdout.write(text if text.endswith("\n") else text + "\n")
    sys.stdout.flush()


def main(argv=None):
    if argv is None:
        argv = sys.argv
    argv = list(argv)
    fix_stdio()

    try:
        if len(argv) < 2:
            sys.stdout.write(HELP)
            return 0

        cmd = argv[1]
        if cmd in ("-v", "--version", "version"):
            sys.stdout.write(VER + "\n")
            return 0
        if cmd in ("-h", "--help", "help"):
            sys.stdout.write(HELP)
            return 0
        if cmd == "mcp":
            mcp_loop()
        elif cmd == "setup":
            kind = "cursor"
            write = False
            for item in argv[2:]:
                if item == "--write":
                    write = True
                elif not item.startswith("-"):
                    kind = item
            setup(kind, write)
        elif cmd == "save":
            text, tag = parse_save(argv[2:])
            emit(save_note(text, tag))
        elif cmd == "search":
            emit(search_notes(" ".join(argv[2:])))
        elif cmd == "list":
            limit = argv[2] if len(argv) > 2 else None
            emit(list_notes(limit))
        elif cmd == "forget":
            if len(argv) < 3:
                raise GiveUp("forget needs an id")
            emit(forget_note(argv[2]))
        else:
            sys.stderr.write("unknown command %s\n\n" % cmd)
            sys.stdout.write(HELP)
            return 1
    except GiveUp as err:
        sys.stderr.write(str(err) + "\n")
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
