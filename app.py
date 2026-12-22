# -*- coding: utf-8 -*-
"""
《计算机文化基础》期末考试工具（正式考试 · 手工组卷版）
==========================================================
流程：教师导入学生名单 → 在“选题组卷”中手工选择理论题与实操题并保存 →
      发布考试（发布时对所选题目做快照）→ 学生凭 准考证号+姓名+班级 登录作答 →
      交卷后学生仅看到“交卷成功”提示，不提供试卷、答案与成绩查看 →
      教师收卷 → 在成绩管理中在线预览/下载学生成果并批改、导出成绩。

技术：Python + Flask，数据以 JSON 文件存储，无需数据库。
启动：python app.py 或双击 start.bat；本机访问 http://127.0.0.1:5050，局域网设备访问本机 IPv4 地址
"""
import csv
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import shutil
import threading
import tempfile
import time
import uuid
import zipfile

from flask import (Flask, abort, flash, jsonify, redirect, render_template,
                   request, send_file, send_from_directory, session, url_for)

import ai_grade

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
QUESTION_DIR = os.path.join(DATA_DIR, "questions")
OPERATION_DIR = os.path.join(DATA_DIR, "operations")
EXAM_DIR = os.path.join(DATA_DIR, "exams")
UPLOAD_DIR = os.path.join(DATA_DIR, "uploads")
MATERIAL_DIR = os.path.join(DATA_DIR, "materials")
OPENED_DIR = os.path.join(DATA_DIR, "opened")
RECORDS_FILE = os.path.join(DATA_DIR, "records.json")
STUDENTS_FILE = os.path.join(DATA_DIR, "students.json")
EXAM_STATE_FILE = os.path.join(DATA_DIR, "exam_state.json")
IP_LOCK_FILE = os.path.join(DATA_DIR, "ip_locks.json")
PAPERS_FILE = os.path.join(DATA_DIR, "papers.json")
LIVE_DIR = os.path.join(DATA_DIR, "live")              # 实时监考：每名考生一个心跳小文件
SWITCH_AUDIT_FILE = os.path.join(DATA_DIR, "switch_audit.json")
CONFIG_FILE = os.environ.get("EXAM_CONFIG_FILE", os.path.join(BASE_DIR, "config.json"))

PORT = int(os.environ.get("PORT", "5050"))
APP_VERSION = "2026.12.06-3"

# 实时监考节奏：学生端每 10 秒心跳一次；45 秒没心跳视为"已离开页面"
LIVE_HEARTBEAT_SECONDS = 10
LIVE_ONLINE_SECONDS = 45
LIVE_SILENT_WARN_SECONDS = 300
SWITCH_AUDIT_LIMIT = 200

TYPE_LABELS = {"single": "单选题", "multiple": "多选题", "judge": "判断题", "fill": "填空题"}
TYPE_SHORT = {"single": "单", "multiple": "多", "judge": "判", "fill": "填"}
TYPE_ORDER = ["single", "multiple", "judge", "fill"]
MODULE_PREFIX = {"computer_basics": "cb", "windows10": "win", "word2010": "wd",
                 "excel2010": "xl", "powerpoint": "ppt"}
OPTION_LETTERS = "ABCDEF"
ALLOWED_EXTENSIONS = {"docx", "doc", "xlsx", "xls", "pptx", "ppt", "jpg", "jpeg",
                      "png", "bmp", "gif", "zip", "rar", "7z", "pdf", "txt"}
MATERIAL_EXTENSIONS = {"zip", "rar", "7z", "docx", "doc", "xlsx", "xls", "pptx", "ppt",
                       "pdf", "txt", "jpg", "jpeg", "png", "bmp"}
IMAGE_EXTENSIONS = {"jpg", "jpeg", "png", "bmp", "gif"}
EXAM_GRACE_SECONDS = 60

STATUS_LABELS = {"idle": "未发布", "running": "考试进行中", "closed": "已结束"}

# 学生端统一提示语：不提供成绩、试卷与解析查看
STUDENT_SEALED_MESSAGE = (
    "本场考试已结束（或已交卷），按考试纪律，系统不向学生提供试卷、答案与成绩查看。"
    "成绩由任课教师统一公布，如有疑问请联系教师。"
)

DEFAULT_CONFIG = {
    "exam": {
        "duration_minutes": 90,
        "pass_score": 60,
        "theory_weight": 0,
        "operation_weight": 100,
        "modules": ["computer_basics", "windows10", "word2010", "excel2010", "powerpoint"],
        "counts": {"single": 0, "multiple": 0, "judge": 0, "fill": 0},
        "operation_counts": {"windows10": 1, "word2010": 1, "excel2010": 1, "powerpoint": 1},
        # 监考教师"换号确认"口令：同一台机器已有人考过（交卷或中途离开）时，
        # 换别的准考证号登录必须输这个口令。支持明文或 sha256$salt$hash。
        "switch_password": "147147",
    },
    "admin_password": "admin123",
    # AI 预评（OpenAI 兼容接口）：只做建议分，教师可在批改弹窗修改后再保存
    "ai": {
        "enabled": False,
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "",
        "model": "deepseek-chat",
        "vision_model": "",
        "timeout": 90,
        "max_images": 4,
    },
}

DEFAULT_EXAM_STATE = {
    "status": "idle",
    "session_id": None,
    "title": "《计算机文化基础》期末考试",
    "published_at": None,
    "closed_at": None,
    "paper": None,
}

_lock = threading.RLock()
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024
# 本地教学工具：模板与静态文件不做长缓存，更新文件后刷新页面即可生效
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
app.jinja_env.auto_reload = True
app.secret_key = secrets.token_hex(32)


# ---------------------------------------------------------------- 基础数据层

def atomic_write(path, data):
    # 临时文件名按线程区分：心跳/监考文件可能同一时刻有多个线程写同一路径，避免抢同一个 tmp
    tmp = "%s.%d.tmp" % (path, threading.get_ident())
    for _ in range(3):
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.05)
    raise


def _read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def hash_password(pwd):
    salt = secrets.token_hex(8)
    digest = hashlib.sha256((salt + pwd).encode("utf-8")).hexdigest()
    return "sha256$%s$%s" % (salt, digest)


def check_password(pwd, stored):
    if stored.startswith("sha256$"):
        try:
            _, salt, digest = stored.split("$", 2)
        except ValueError:
            return False
        calc = hashlib.sha256((salt + pwd).encode("utf-8")).hexdigest()
        return hmac.compare_digest(calc, digest)
    return hmac.compare_digest(pwd, stored)


def load_config():
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if os.path.exists(CONFIG_FILE):
        try:
            user_cfg = _read_json(CONFIG_FILE)
            if isinstance(user_cfg.get("exam"), dict):
                cfg["exam"].update(user_cfg["exam"])
            if "admin_password" in user_cfg:
                cfg["admin_password"] = user_cfg["admin_password"]
            if isinstance(user_cfg.get("ai"), dict):
                cfg["ai"].update(user_cfg["ai"])
        except (OSError, ValueError):
            pass
    if not str(cfg["admin_password"]).startswith("sha256$"):
        cfg["admin_password"] = hash_password(cfg["admin_password"])
        save_config(cfg)
    return cfg


def save_config(cfg):
    atomic_write(CONFIG_FILE, cfg)


CONFIG = load_config()


def load_exam_state():
    state = json.loads(json.dumps(DEFAULT_EXAM_STATE))
    if os.path.exists(EXAM_STATE_FILE):
        try:
            state.update(_read_json(EXAM_STATE_FILE))
        except (OSError, ValueError):
            pass
    return state


def save_exam_state(state):
    atomic_write(EXAM_STATE_FILE, state)


# ---------------------------------------------------------------- 本机使用登记（防换号替考）
# 一台机器（IP）在本场考试里只登记一个考生。有人交卷或中途离开后，
# 同一台机器再登录别的准考证号，必须由监考教师输入口令放行。

def load_ip_locks():
    """返回 {"session_id": ..., "locks": {ip: {student_id, name, paper_id, submitted, at}}}。
    考试换了场次（session_id 变了）就整体作废，不用手动清。"""
    session_id = load_exam_state().get("session_id")
    data = {}
    if os.path.exists(IP_LOCK_FILE):
        try:
            data = _read_json(IP_LOCK_FILE)
        except (OSError, ValueError):
            data = {}
    if not isinstance(data, dict) or data.get("session_id") != session_id:
        return {"session_id": session_id, "locks": {}}
    locks = data.get("locks")
    return {"session_id": session_id, "locks": locks if isinstance(locks, dict) else {}}


def save_ip_locks(data):
    atomic_write(IP_LOCK_FILE, data)


def client_ip():
    """取本机 IP。局域网直连时就是这台机器自己的地址。"""
    return (request.remote_addr or "local").strip()


def ip_lock_get(ip):
    return load_ip_locks()["locks"].get(ip)


def ip_lock_bind(ip, student, paper_id=None):
    data = load_ip_locks()
    sid = (student.get("id") or student.get("student_id")) if isinstance(student, dict) else student
    data["locks"][ip] = {
        "student_id": sid,
        "name": student.get("name", "") if isinstance(student, dict) else "",
        "paper_id": paper_id,
        "submitted": False,
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    save_ip_locks(data)


def ip_lock_mark_submitted(ip, paper=None):
    data = load_ip_locks()
    item = data["locks"].get(ip)
    if item is None:
        # 兜底：自动交卷等路径没有绑定记录时，按试卷补一条
        if not paper:
            return
        item = data["locks"][ip] = {"student_id": paper.get("student_id", ""),
                                    "name": paper.get("student_name", ""),
                                    "paper_id": paper.get("id"),
                                    "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    elif paper and item.get("student_id") and paper.get("student_id") \
            and item["student_id"] != paper["student_id"]:
        return          # 这台机已被教师换给别的考生，别把别人的交卷算到当前登记人头上
    item["submitted"] = True
    item["submitted_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    if paper:
        item["paper_id"] = paper.get("id")
    save_ip_locks(data)


# 换号口令的暴力尝试限速（按 IP，5 分钟内错 5 次就停一会儿）
_switch_fails = {}
SWITCH_FAIL_WINDOW = 300
SWITCH_FAIL_LIMIT = 5


def switch_blocked(ip):
    now = time.time()
    fails = [t for t in _switch_fails.get(ip, []) if now - t < SWITCH_FAIL_WINDOW]
    _switch_fails[ip] = fails
    return len(fails) >= SWITCH_FAIL_LIMIT


def switch_fail(ip):
    _switch_fails.setdefault(ip, []).append(time.time())


# ---------------------------------------------------------------- 换号审计
# ip_locks 里一个 IP 只保留"当前登记人"，换过人之后前一条就被覆盖了。
# 监考要能事后追查"哪台机器换过谁"，所以换号放行时单独记一条流水。

def load_switch_audit():
    if not os.path.exists(SWITCH_AUDIT_FILE):
        return []
    try:
        events = _read_json(SWITCH_AUDIT_FILE).get("events", [])
    except (OSError, ValueError):
        return []
    return events if isinstance(events, list) else []


def append_switch_audit(event):
    with _lock:
        events = load_switch_audit()
        events.insert(0, event)
        del events[SWITCH_AUDIT_LIMIT:]
        atomic_write(SWITCH_AUDIT_FILE, {"events": events})


# ---------------------------------------------------------------- 实时监考（心跳）
# 每名考生在 data/live/<paper_id>.json 里留一份轻量状态（约 200 字节）。
# 心跳只写自己那一份，不去抢 10KB 试卷快照的锁；管理端聚合读这些小文件。

def live_path(paper_id):
    return os.path.join(LIVE_DIR, paper_id + ".json")


def load_live(paper_id):
    if not re.fullmatch(r"[0-9a-f]{12}", paper_id or ""):
        return None
    try:
        return _read_json(live_path(paper_id))
    except (OSError, ValueError):
        return None


def save_live(state):
    os.makedirs(LIVE_DIR, exist_ok=True)
    atomic_write(live_path(state["paper_id"]), state)


def remove_live(paper_id):
    try:
        os.remove(live_path(paper_id))
    except OSError:
        pass


def load_all_live(session_id=None):
    """读取本场全部心跳文件：{paper_id: state}"""
    result = {}
    if not os.path.isdir(LIVE_DIR):
        return result
    for name in os.listdir(LIVE_DIR):
        if not name.endswith(".json"):
            continue
        try:
            state = _read_json(os.path.join(LIVE_DIR, name))
        except (OSError, ValueError):
            continue
        if not isinstance(state, dict) or not state.get("paper_id"):
            continue
        if session_id is not None and state.get("session_id") != session_id:
            continue
        result[state["paper_id"]] = state
    return result


def clear_live(session_id=None):
    """发布新场次时清掉上一场的监考状态"""
    if not os.path.isdir(LIVE_DIR):
        return 0
    removed = 0
    for name in os.listdir(LIVE_DIR):
        if not name.endswith(".json"):
            continue
        path = os.path.join(LIVE_DIR, name)
        if session_id is not None:
            try:
                state = _read_json(path)
            except (OSError, ValueError):
                state = {}
            if state.get("session_id") != session_id:
                continue
        try:
            os.remove(path)
            removed += 1
        except OSError:
            pass
    return removed


def live_touch(paper, ip, entering=False):
    """学生进入考试页时登记/刷新心跳文件；再次进入算一次刷新（首次进入不算）"""
    existing = load_live(paper["id"])
    state = existing or {
        "paper_id": paper["id"],
        "session_id": paper.get("session_id"),
        "student_id": paper.get("student_id", ""),
        "name": paper.get("student_name", ""),
        "class_name": paper.get("class_name", ""),
        "ip": ip,
        "started_at": paper.get("started_at"),
        "first_seen": time.strftime("%Y-%m-%d %H:%M:%S"),
        "reloads": 0,
        "leaves": 0,
        "beats": 0,
    }
    if entering and existing:
        state["reloads"] = int(state.get("reloads") or 0) + 1
    state["ip"] = ip or state.get("ip")
    state["last_seen"] = time.time()
    state["last_seen_text"] = time.strftime("%Y-%m-%d %H:%M:%S")
    state["answered"] = count_answered(paper)
    state["total"] = paper.get("total", 0)
    save_live(state)
    return state


def live_beat(state, ip, visible=True):
    now = time.time()
    state = dict(state or {})
    state["ip"] = ip or state.get("ip")
    state["last_seen"] = now
    state["last_seen_text"] = time.strftime("%Y-%m-%d %H:%M:%S")
    state["beats"] = int(state.get("beats") or 0) + 1
    state["visible"] = bool(visible)
    if not visible:
        state["leaves"] = int(state.get("leaves") or 0) + 1
    save_live(state)
    return state


def count_answered(paper):
    answers = paper.get("answers") or {}
    n = 0
    for val in answers.values():
        if val in (None, "", [], {}):
            continue
        n += 1
    return n


def load_papers():
    """试卷库：每份试卷包含题目 id 与逐题分值"""
    if os.path.exists(PAPERS_FILE):
        try:
            papers = _read_json(PAPERS_FILE).get("papers", [])
            return papers if isinstance(papers, list) else []
        except (OSError, ValueError):
            return []
    # 旧版单试卷迁移：exam_paper.json（仅 id 列表）→ 试卷库（默认分值）
    legacy = os.path.join(DATA_DIR, "exam_paper.json")
    if os.path.exists(legacy):
        try:
            old = _read_json(legacy)
        except (OSError, ValueError):
            return []
        theory = [{"id": qid, "score": 2.0} for qid in (old.get("theory") or [])]
        ops = []
        for oid in old.get("operations") or []:
            _, _, op = find_operation(oid)
            ops.append({"id": oid, "score": float((op or {}).get("max_points") or 10)})
        paper = {
            "id": uuid.uuid4().hex[:12],
            "name": "期末考试试卷",
            "theory": theory,
            "operations": ops,
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        save_papers([paper])
        try:
            os.replace(legacy, legacy + ".migrated")
        except OSError:
            pass
        return [paper]
    return []


def save_papers(papers):
    atomic_write(PAPERS_FILE, {"papers": papers})


def paper_total(p):
    th = sum(float(e.get("score") or 0) for e in (p.get("theory") or []))
    op = sum(float(e.get("score") or 0) for e in (p.get("operations") or []))
    return round(th, 1), round(op, 1)


def paper_summary(p):
    th_total, op_total = paper_total(p)
    return {
        "id": p["id"], "name": p.get("name", ""),
        "theory_count": len(p.get("theory") or []),
        "op_count": len(p.get("operations") or []),
        "theory_total": th_total, "op_total": op_total,
        "total": round(th_total + op_total, 1),
        "updated_at": p.get("updated_at", ""),
    }


def find_paper(paper_id):
    for p in load_papers():
        if p.get("id") == paper_id:
            return p
    return None


def resolve_paper_entries(p):
    """把试卷条目（id+分值）解析为完整题目对象；返回 (理论题, 实操题, 缺失 id 列表)"""
    theory, ops, missing = [], [], []
    seen_q, seen_o = set(), set()
    for entry in p.get("theory") or []:
        qid = str(entry.get("id") or "")
        score = float(entry.get("score") or 0)
        if not qid or qid in seen_q:
            continue
        seen_q.add(qid)
        key, _, q = find_question(qid)
        if q is None or score <= 0:
            missing.append(qid)
            continue
        qq = dict(q)
        qq["module"] = key
        qq["score"] = score
        theory.append(qq)
    for entry in p.get("operations") or []:
        oid = str(entry.get("id") or "")
        score = float(entry.get("score") or 0)
        if not oid or oid in seen_o:
            continue
        seen_o.add(oid)
        key, _, op = find_operation(oid)
        if op is None or score <= 0:
            missing.append(oid)
            continue
        oo = dict(op)
        oo["module"] = key
        oo["score"] = score
        ops.append(oo)
    return theory, ops, missing


def load_students():
    data = {"classes": [], "students": []}
    if os.path.exists(STUDENTS_FILE):
        try:
            loaded = _read_json(STUDENTS_FILE)
            data["classes"] = list(loaded.get("classes") or [])
            data["students"] = list(loaded.get("students") or [])
        except (OSError, ValueError):
            pass
    for s in data["students"]:
        if s.get("class") and s["class"] not in data["classes"]:
            data["classes"].append(s["class"])
    return data


def save_students(data):
    data["classes"] = sorted(set(c for c in data["classes"] if c))
    atomic_write(STUDENTS_FILE, data)


def find_student(student_id):
    for s in load_students()["students"]:
        if s.get("id") == student_id:
            return s
    return None


def module_files():
    metas = []
    for key in CONFIG["exam"]["modules"]:
        path = os.path.join(QUESTION_DIR, key + ".json")
        if os.path.exists(path):
            try:
                data = _read_json(path)
                metas.append({"key": key, "name": data.get("name", key)})
            except (OSError, ValueError):
                continue
    return metas


def operation_modules():
    metas = []
    for key in CONFIG["exam"]["modules"]:
        path = os.path.join(OPERATION_DIR, key + ".json")
        if os.path.exists(path):
            try:
                data = _read_json(path)
                metas.append({"key": key, "name": data.get("name", key)})
            except (OSError, ValueError):
                continue
    return metas


def load_module_questions(key):
    return _read_json(os.path.join(QUESTION_DIR, key + ".json"))


def save_module_questions(key, data):
    atomic_write(os.path.join(QUESTION_DIR, key + ".json"), data)


def load_operations(key):
    return _read_json(os.path.join(OPERATION_DIR, key + ".json"))


def save_operations(key, data):
    atomic_write(os.path.join(OPERATION_DIR, key + ".json"), data)


def load_records():
    if not os.path.exists(RECORDS_FILE):
        return []
    try:
        records = _read_json(RECORDS_FILE).get("records", [])
    except (OSError, ValueError):
        try:
            bak = RECORDS_FILE + ".broken-" + time.strftime("%Y%m%d-%H%M%S")
            os.replace(RECORDS_FILE, bak)
            print("[警告] records.json 损坏，已备份为 %s" % os.path.basename(bak))
        except OSError:
            pass
        return []
    return records


def save_records(records):
    atomic_write(RECORDS_FILE, {"records": records})


def get_record(record_id):
    for r in load_records():
        if r.get("id") == record_id:
            return r
    return None


def save_paper(paper):
    atomic_write(os.path.join(EXAM_DIR, paper["id"] + ".json"), paper)


def paper_path(paper_id):
    return os.path.join(EXAM_DIR, paper_id + ".json")


def load_paper(paper_id):
    if not re.fullmatch(r"[0-9a-f]{12}", paper_id or ""):
        return None
    if not os.path.exists(paper_path(paper_id)):
        return None
    try:
        paper = _read_json(paper_path(paper_id))
    except (OSError, ValueError):
        return None
    for q in paper.get("questions", []):
        q.setdefault("qid", q.get("id", ""))
    for op in paper.get("operations", []):
        op.setdefault("op_id", op.get("id", ""))
    return paper


def find_open_paper(session_id, student_id):
    if not os.path.isdir(EXAM_DIR):
        return None
    for name in os.listdir(EXAM_DIR):
        if not name.endswith(".json"):
            continue
        try:
            paper = _read_json(os.path.join(EXAM_DIR, name))
        except (OSError, ValueError):
            continue
        if paper.get("session_id") == session_id and paper.get("student_id") == student_id:
            return paper
    return None


# ---------------------------------------------------------------- 组卷与判分

def distribute_points(total_points, n):
    tenths = int(round(float(total_points) * 10))
    per = tenths // n if n else 0
    points = [per / 10.0] * n
    points[0] = (tenths - per * (n - 1)) / 10.0
    return points


def build_paper(session_id, student):
    state = load_exam_state()
    snap = state.get("paper") or {}
    theory_src = snap.get("theory") or []
    ops_src = snap.get("operations") or []

    questions = []
    for q in theory_src:
        qq = dict(q)
        qq["qid"] = qq.get("id")
        qq["score"] = float(qq.get("score") or 0)
        questions.append(qq)

    ops = []
    for op in ops_src:
        oo = dict(op)
        oo["op_id"] = oo.get("id")
        oo["rubric_points"] = oo.get("max_points")
        oo["max_points"] = float(oo.get("score") or 0)
        ops.append(oo)

    theory_weight = round(sum(float(q.get("score") or 0) for q in questions), 1)
    op_weight = round(sum(float(o.get("max_points") or 0) for o in ops), 1)

    paper = {
        "id": uuid.uuid4().hex[:12],
        "session_id": session_id,
        "kind": "exam",
        "name": state.get("title") or DEFAULT_EXAM_STATE["title"],
        "student_id": student["id"],
        "student_name": student["name"],
        "class_name": student.get("class", ""),
        "duration_minutes": int(snap.get("duration_minutes") or CONFIG["exam"]["duration_minutes"]),
        "started_at": time.time(),
        "theory_weight": theory_weight,
        "operation_weight": op_weight,
        "ops_expected": len(ops_src),
        "total": len(questions),
        "questions": questions,
        "operations": ops,
        "uploads": {},
    }
    save_paper(paper)
    return paper


FULLWIDTH = str.maketrans({chr(c): chr(c - 0xFEE0) for c in range(0xFF01, 0xFF5F)})


def normalize_text(s):
    if s is None:
        return ""
    s = str(s).translate(FULLWIDTH).strip().lower()
    s = s.replace("　", " ")
    return re.sub(r"\s+", "", s)


def check_answer(q, user_answer):
    t = q["type"]
    if user_answer is None:
        return False
    if t == "single":
        return str(user_answer).strip() == str(q["answer"]).strip()
    if t == "judge":
        return str(user_answer).strip() == ("A" if q["answer"] == "正确" else "B")
    if t == "multiple":
        return (isinstance(user_answer, list) and bool(user_answer)
                and len(user_answer) == len(q["answer"]) and set(user_answer) == set(q["answer"]))
    if t == "fill":
        accept = q["answer"] if isinstance(q["answer"], list) else [q["answer"]]
        candidates = user_answer if isinstance(user_answer, list) else [user_answer]
        return any(normalize_text(u) == normalize_text(a) for u in candidates for a in accept)
    return False


def grade_theory(paper, answers):
    details, by_module, by_type = [], {}, {}
    correct = 0
    earned = 0.0
    for q in paper["questions"]:
        ua = answers.get(q["qid"]) if isinstance(answers, dict) else None
        ok = check_answer(q, ua)
        correct += 1 if ok else 0
        if ok:
            earned += float(q.get("score") or 0)
        details.append({"qid": q["qid"], "user_answer": ua, "correct": ok,
                        "score": float(q.get("score") or 0)})
        m = by_module.setdefault(q["module"], {"total": 0, "correct": 0})
        m["total"] += 1
        m["correct"] += 1 if ok else 0
        t = by_type.setdefault(q["type"], {"total": 0, "correct": 0})
        t["total"] += 1
        t["correct"] += 1 if ok else 0
    return {"score": round(earned, 1), "correct": correct, "details": details,
            "by_module": by_module, "by_type": by_type}


def recalc_record(record):
    ops = record.get("operations") or []
    if ops and any(op.get("score") is None for op in ops):
        record["graded"] = False
        record["final_score"] = None
        record["pass"] = None
    else:
        total = round(record["score"] + sum(float(op.get("score") or 0) for op in ops), 1)
        record["final_score"] = total
        record["graded"] = True
        record["pass"] = total >= float(CONFIG["exam"]["pass_score"])


def finish_exam(paper, answers=None, auto_closed=False, ip=None):
    with _lock:
        existing = get_record(paper["id"])
        if existing is not None:
            try:
                os.remove(paper_path(paper["id"]))
            except OSError:
                pass
            return existing
        # 答案已在心跳里落过盘，交卷时以前端提交的为准、与已存答案合并；
        # 超时自动交卷没有前端提交，直接取已存答案，不再交白卷。
        stored = paper.get("answers") or {}
        if not answers:
            answers = stored
        elif stored:
            merged = dict(stored)
            merged.update(answers)
            answers = merged
        theory = grade_theory(paper, answers)
        ops = []
        for op in paper["operations"]:
            up_files = _op_files(paper["uploads"].get(op["op_id"]))
            up = up_files[-1] if up_files else {}
            ops.append({
                "op_id": op["op_id"], "module": op["module"], "title": op["title"],
                "task": op["task"], "requirements": op.get("requirements") or [],
                "submit_type": op.get("submit_type", "file"),
                "attachment": op.get("attachment"),
                "rubric_points": op.get("rubric_points"),
                "max_points": op.get("max_points"), "score": None,
                "filename": up.get("filename"), "display_name": up.get("display_name"),
                "size": up.get("size"), "files": up_files,
            })
        now = time.time()
        overtime = bool(paper["duration_minutes"]
                        and not auto_closed
                        and now - paper["started_at"] > paper["duration_minutes"] * 60 + EXAM_GRACE_SECONDS)
        if not ip:
            # 自动收卷时没有 request 上下文里正确的学生 IP，从本机登记表反查
            for lock_ip, lock in load_ip_locks()["locks"].items():
                if lock.get("paper_id") == paper["id"]:
                    ip = lock_ip
                    break
        record = {
            "id": paper["id"],
            "session_id": paper.get("session_id"),
            "student_id": paper.get("student_id", ""),
            "name": paper.get("student_name") or paper.get("name", ""),
            "class_name": paper.get("class_name", ""),
            "exam_title": paper.get("name", ""),
            "ip": ip or "",
            "created": time.strftime("%Y-%m-%d %H:%M:%S"),
            "duration_planned": paper["duration_minutes"],
            "duration_used": max(0, int(now - paper["started_at"])),
            "overtime": overtime,
            "auto_closed": auto_closed,
            "theory_weight": paper["theory_weight"],
            "operation_weight": paper["operation_weight"],
            "score": theory["score"],
            "correct": theory["correct"],
            "total": paper["total"],
            "by_module": theory["by_module"],
            "by_type": theory["by_type"],
            "questions": paper["questions"],
            "answers": theory["details"],
            "operations": ops,
        }
        recalc_record(record)
        records = load_records()
        records.insert(0, record)
        save_records(records)
        try:
            os.remove(paper_path(paper["id"]))
        except OSError:
            pass
        return record


def _manual_pending(op):
    """该题 AI 评分是否仍待人工核对：AI 标记需核对、尚未人工核对、且当前分数仍为 AI 给出。"""
    ai = op.get("ai_grade") or {}
    if not ai.get("needs_manual"):
        return False
    if ai.get("confirmed"):
        return False
    return op.get("graded_by") == "ai"


def _mark_manual_confirmed(op):
    """教师保存批改即视为已人工核对：保留 AI 原始依据，仅记录核对时间。"""
    ai = op.get("ai_grade")
    if isinstance(ai, dict) and ai.get("needs_manual") and not ai.get("confirmed"):
        ai["confirmed"] = True
        ai["confirmed_at"] = time.strftime("%Y-%m-%d %H:%M:%S")


def record_summary(r):
    ops = r.get("operations") or []
    op_sum = None
    if ops and all(op.get("score") is not None for op in ops):
        op_sum = round(sum(float(op["score"]) for op in ops), 1)
    return {
        "id": r["id"], "student_id": r.get("student_id", ""), "name": r["name"],
        "class_name": r.get("class_name", ""), "exam_title": r.get("exam_title", ""),
        "session_id": r.get("session_id", ""), "ip": r.get("ip", ""),
        "created": r.get("created", ""), "duration_used": r.get("duration_used", 0),
        "overtime": r.get("overtime", False), "auto_closed": r.get("auto_closed", False),
        "score": r.get("score", 0), "final_score": r.get("final_score"),
        "graded": r.get("graded", True), "pass": r.get("pass"),
        "correct": r.get("correct", 0), "total": r.get("total", 0),
        "theory_weight": r.get("theory_weight", 0),
        "operation_weight": r.get("operation_weight", 0),
        "op_sum": op_sum, "op_count": len(ops),
        "uploaded_count": sum(1 for op in ops if op.get("filename")),
        "manual_count": sum(1 for op in ops if _manual_pending(op)),
    }


# ---------------------------------------------------------------- 访问控制

def is_admin():
    return bool(session.get("admin"))


def record_granted(record_id):
    return record_id in (session.get("seen_records") or [])


def grant_record(record_id):
    seen = session.get("seen_records") or []
    if record_id not in seen:
        seen.append(record_id)
    session["seen_records"] = seen[-50:]


def sealed_response():
    return render_template("exam_closed.html", message=STUDENT_SEALED_MESSAGE), 403


# ---------------------------------------------------------------- 模板助手

@app.template_filter("answer_text")
def answer_text(value):
    if value is None:
        return "未作答"
    if isinstance(value, list):
        return "、".join(str(v) for v in value)
    return str(value)


@app.template_filter("fmt_duration")
def fmt_duration(seconds):
    seconds = int(seconds or 0)
    m, s = divmod(seconds, 60)
    if m >= 60:
        h, m = divmod(m, 60)
        return "%d小时%d分" % (h, m)
    return "%d分%d秒" % (m, s) if m else "%d秒" % s


@app.template_filter("fmt_points")
def fmt_points(value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return value
    return "%g" % v


@app.context_processor
def inject_globals():
    return {
        "module_names": {m["key"]: m["name"] for m in module_files()},
        "type_labels": TYPE_LABELS,
        "type_short": TYPE_SHORT,
        "type_order": TYPE_ORDER,
        "status_labels": STATUS_LABELS,
        "app_version": APP_VERSION,
    }


@app.after_request
def no_cache_html(resp):
    """页面 HTML 不做浏览器缓存，避免升级后仍显示旧版页面"""
    if resp.mimetype == "text/html":
        resp.headers["Cache-Control"] = "no-store, must-revalidate"
        resp.headers["Pragma"] = "no-cache"
    return resp


# ---------------------------------------------------------------- 考生页面

def current_paper_stats():
    """首页展示数据：考试进行中显示发布快照，否则显示最近编辑的试卷"""
    state = load_exam_state()
    snap = state.get("paper") or {}
    if state.get("status") == "running" and (snap.get("theory") or snap.get("operations")):
        th = snap.get("theory") or []
        ops = snap.get("operations") or []
        t_total = round(sum(float(x.get("score") or 0) for x in th), 1)
        o_total = round(sum(float(x.get("score") or 0) for x in ops), 1)
        return {
            "title": snap.get("name") or state.get("title") or DEFAULT_EXAM_STATE["title"],
            "duration": int(snap.get("duration_minutes") or CONFIG["exam"]["duration_minutes"]),
            "theory_count": len(th), "op_count": len(ops),
            "theory_total": t_total, "op_total": o_total,
            "full": round(t_total + o_total, 1),
            "published": True,
            "source": "exam",
        }
    papers = sorted(load_papers(), key=lambda p: p.get("updated_at") or "", reverse=True)
    if papers:
        p = papers[0]
        t_total, o_total = paper_total(p)
        return {
            "title": p.get("name") or DEFAULT_EXAM_STATE["title"],
            "duration": int(CONFIG["exam"]["duration_minutes"]),
            "theory_count": len(p.get("theory") or []),
            "op_count": len(p.get("operations") or []),
            "theory_total": t_total, "op_total": o_total,
            "full": round(t_total + o_total, 1),
            "published": False,
            "source": "draft",
        }
    return {
        "title": DEFAULT_EXAM_STATE["title"],
        "duration": int(CONFIG["exam"]["duration_minutes"]),
        "theory_count": 0, "op_count": 0,
        "theory_total": 0.0, "op_total": 0.0,
        "full": 0.0, "published": False, "source": "none",
    }


@app.route("/")
def index():
    return render_index()


def render_index(**extra):
    """渲染首页（准考证）。换号被拦时也走这里，保留学生已填的内容。"""
    state = load_exam_state()
    students = load_students()
    ctx = {
        "state": state,
        "classes": students["classes"],
        "student_count": len(students["students"]),
        "stats": current_paper_stats(),
        "today": time.strftime("%Y-%m-%d"),
        "form": {},
        "ip_block": None,
    }
    ctx.update(extra)
    return render_template("index.html", **ctx)


@app.post("/start")
def start():
    state = load_exam_state()
    if state["status"] != "running":
        flash("考试尚未开始或已结束，无法进入考场", "error")
        return redirect(url_for("index"))
    student_id = (request.form.get("student_id") or "").strip()
    name = (request.form.get("name") or "").strip()
    class_name = (request.form.get("class_name") or "").strip()
    switch_pwd = (request.form.get("switch_password") or "").strip()
    if not student_id or not name or not class_name:
        flash("请完整填写准考证号、姓名并选择班级", "error")
        return redirect(url_for("index"))
    student = find_student(student_id)
    if student is None:
        flash("准考证号不存在，请核对后重试或联系监考老师", "error")
        return redirect(url_for("index"))
    if student["name"] != name:
        flash("姓名与准考证号不匹配，请核对后重试", "error")
        return redirect(url_for("index"))
    if student.get("class") != class_name:
        flash("所选班级与该准考证号不一致，请重新选择", "error")
        return redirect(url_for("index"))
    roster = state.get("student_roster")
    if isinstance(roster, list) and not any(
            s.get("id") == student_id and s.get("class") == class_name for s in roster):
        flash("本场考试未对该班级开放，请联系监考老师", "error")
        return redirect(url_for("index"))

    # —— 已交卷直接拒绝：放在换号校验之前，免得老师白输一次口令 ——
    for r in load_records():
        if r.get("session_id") == state["session_id"] and r.get("student_id") == student_id:
            flash("该准考证号已交卷，不能重复参加考试", "error")
            return redirect(url_for("index"))

    # —— 本机换号检查：这台机器本场已经登记过别的考生，必须教师输口令 ——
    ip = client_ip()
    lock = ip_lock_get(ip)
    if lock and lock.get("student_id") and lock["student_id"] != student_id:
        expected = str(CONFIG["exam"].get("switch_password") or "")
        blocked = switch_blocked(ip)
        ok_pwd = bool(switch_pwd) and not blocked and check_password(switch_pwd, expected)
        if not ok_pwd:
            if blocked:
                flash("口令错误次数过多，请 5 分钟后再试", "error")
            elif switch_pwd:
                switch_fail(ip)
                flash("教师确认口令错误，请联系监考老师", "error")
            else:
                flash("本机已有其他考生登录过，换人考试需监考老师输入确认口令", "error")
            return render_index(form={"student_id": student_id, "name": name,
                                      "class_name": class_name},
                                ip_block={"name": lock.get("name") or "其他考生",
                                          "student_id": lock.get("student_id"),
                                          "submitted": bool(lock.get("submitted"))})
        _switch_fails.pop(ip, None)
        # 监考流水：这台机器从谁换成了谁，供"实时监考"面板与事后追查
        append_switch_audit({
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "session_id": state["session_id"],
            "ip": ip,
            "from_id": lock.get("student_id", ""),
            "from_name": lock.get("name", ""),
            "from_submitted": bool(lock.get("submitted")),
            "to_id": student_id,
            "to_name": name,
        })

    with _lock:
        for r in load_records():
            if r.get("session_id") == state["session_id"] and r.get("student_id") == student_id:
                flash("该准考证号已交卷，不能重复参加考试", "error")
                return redirect(url_for("index"))
        existing = find_open_paper(state["session_id"], student_id)
        if existing is not None:
            ip_lock_bind(ip, student, existing["id"])
            return redirect(url_for("exam_page", paper_id=existing["id"]))
        paper = build_paper(state["session_id"], student)
    if not paper["total"] and not paper["operations"]:
        try:
            os.remove(paper_path(paper["id"]))
        except OSError:
            pass
        flash("本场考试尚未组卷，请联系监考老师", "error")
        return redirect(url_for("index"))
    ip_lock_bind(ip, student, paper["id"])
    return redirect(url_for("exam_page", paper_id=paper["id"]))


def paper_usable(paper):
    state = load_exam_state()
    return (state["status"] == "running" and state.get("session_id") == paper.get("session_id"))


@app.get("/exam/<paper_id>")
def exam_page(paper_id):
    paper = load_paper(paper_id)
    if paper is None:
        flash("试卷不存在或已交卷", "error")
        return redirect(url_for("index"))
    if not paper_usable(paper):
        flash("考试已结束，试卷已失效", "error")
        return redirect(url_for("index"))
    remaining = None
    if paper["duration_minutes"]:
        remaining = max(0, int(paper["duration_minutes"] * 60 - (time.time() - paper["started_at"])))
        if remaining <= 0:
            record = finish_exam(paper, paper.get("answers") or {}, ip=client_ip())
            remove_live(paper["id"])
            grant_record(record["id"])
            ip_lock_mark_submitted(client_ip(), paper)
            flash("考试时间已结束，系统已自动交卷", "info")
            return redirect(url_for("done_page", record_id=record["id"]))
    paper_view = {
        "id": paper["id"], "name": paper["name"],
        "student_id": paper.get("student_id", ""),
        "student_name": paper.get("student_name", ""),
        "class_name": paper.get("class_name", ""),
        "duration_minutes": paper["duration_minutes"],
        "remaining_seconds": remaining,
        "total": paper["total"],
        "operation_weight": paper["operation_weight"],
        "theory_weight": paper["theory_weight"],
        "ops_expected": paper.get("ops_expected", 0),
        "answers": paper.get("answers") or {},
        "saved_at": paper.get("answers_saved_at"),
    }
    live_touch(paper, client_ip(), entering=True)
    questions = [{"qid": q["qid"], "type": q["type"], "stem": q["stem"],
                  "options": q["options"], "module": q["module"],
                  "score": q.get("score")} for q in paper["questions"]]
    ops = []
    for op in paper["operations"]:
        v = dict(op)
        # 评分要点/评分细则是给教师批改看的（review.html），学生端一律不下发：
        # 模板里已删掉"评分要点"区块，这里再把数据摘掉，避免答案随页面源码泄露。
        v.pop("requirements", None)
        v.pop("rubric_points", None)
        v["uploaded"] = paper["uploads"].get(op["op_id"])
        ops.append(v)
    return render_template("exam.html", paper_view=paper_view, questions=questions, ops=ops)


@app.post("/exam/<paper_id>/submit")
def submit_exam(paper_id):
    with _lock:
        paper = load_paper(paper_id)
        if paper is None:
            return jsonify({"error": "试卷不存在或已交卷"}), 404
        if not paper_usable(paper):
            return jsonify({"error": "考试已结束，无法交卷"}), 400
        data = request.get_json(silent=True) or {}
        record = finish_exam(paper, data.get("answers") or {}, ip=client_ip())
        remove_live(paper["id"])
        ip_lock_mark_submitted(client_ip(), paper)     # 本机标记"已交卷"，换人需教师口令
    grant_record(record["id"])
    return jsonify({"redirect": url_for("done_page", record_id=record["id"])})


@app.post("/exam/<paper_id>/heartbeat")
def exam_heartbeat(paper_id):
    """学生端周期心跳：顺手把答案落盘，刷新/断网后可原样恢复，超时自动交卷也不再交白卷"""
    data = request.get_json(silent=True) or {}
    answers = data.get("answers")
    with _lock:
        paper = load_paper(paper_id)
        if paper is None:
            return jsonify({"error": "试卷不存在或已交卷", "gone": True}), 404
        if not paper_usable(paper):
            return jsonify({"error": "考试已结束", "gone": True}), 400
        if isinstance(answers, dict) and answers:
            merged = dict(paper.get("answers") or {})
            changed = merged != {**merged, **answers}
            merged.update(answers)
            paper["answers"] = merged
            if changed:
                paper["answers_saved_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                save_paper(paper)
        state = load_live(paper["id"]) or {
            "paper_id": paper["id"],
            "session_id": paper.get("session_id"),
            "student_id": paper.get("student_id", ""),
            "name": paper.get("student_name", ""),
            "class_name": paper.get("class_name", ""),
            "ip": client_ip(),
            "started_at": paper.get("started_at"),
            "first_seen": time.strftime("%Y-%m-%d %H:%M:%S"),
            "reloads": 0,
            "leaves": 0,
            "beats": 0,
        }
        answered = count_answered(paper)
        total = paper.get("total", 0)
        duration = paper.get("duration_minutes")
        started_at = paper.get("started_at")
        saved_at = paper.get("answers_saved_at")
    # 心跳文件每人独立一份：放到锁外只写一次，避免和上传/交卷抢全局锁
    vis = bool(data.get("visible", True))
    now = time.time()
    state = dict(state)
    state["ip"] = client_ip() or state.get("ip")
    state["last_seen"] = now
    state["last_seen_text"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))
    state["beats"] = int(state.get("beats") or 0) + 1
    state["visible"] = vis
    if not vis:
        state["leaves"] = int(state.get("leaves") or 0) + 1
    state["answered"] = answered
    state["total"] = total
    if not os.path.exists(paper_path(paper_id)):
        # 交卷/收卷已把试卷清掉，迟到的旧心跳不得复活监考记录
        remove_live(paper_id)
    else:
        save_live(state)
    remaining = None
    if duration:
        remaining = max(0, int(duration * 60 - (now - started_at)))
    return jsonify({"ok": True, "answered": answered, "total": total,
                    "remaining": remaining, "saved_at": saved_at,
                    "heartbeat_seconds": LIVE_HEARTBEAT_SECONDS})


MAX_FILES_PER_OP = 12          # 单道实操题最多保留的上传文件数（截图类题目一般 3~6 张）


def _op_files(entry):
    """把上传记录归一化为文件列表，兼容旧数据（只有单个 filename 的记录）"""
    if not entry:
        return []
    files = entry.get("files")
    if isinstance(files, list) and files:
        return [dict(x) for x in files if isinstance(x, dict) and x.get("filename")]
    if entry.get("filename"):
        return [{"filename": entry["filename"],
                 "display_name": entry.get("display_name"),
                 "size": entry.get("size")}]
    return []


def _upload_entry(files):
    """由文件列表生成上传记录：files 为完整列表，顶层字段取最后一个文件（兼容旧前端/导出）"""
    entry = {"files": files}
    if files:
        entry.update({"filename": files[-1]["filename"],
                      "display_name": files[-1]["display_name"],
                      "size": files[-1]["size"]})
    return entry


@app.post("/exam/<paper_id>/upload/<op_id>")
def upload_operation(paper_id, op_id):
    if not re.fullmatch(r"[A-Za-z0-9-]{1,40}", op_id or ""):
        return jsonify({"error": "参数不合法"}), 400
    # 预检只做轻量校验，不读请求体；真正的读文件与落临时文件都放在锁外，
    # 避免一个慢客户端上传时把全站的心跳/下载/交卷全部堵在全局锁上。
    with _lock:
        paper = load_paper(paper_id)
        if paper is None:
            return jsonify({"error": "试卷不存在或已交卷"}), 404
        if not paper_usable(paper):
            return jsonify({"error": "考试已结束，无法上传"}), 400
        if op_id not in [op["op_id"] for op in paper["operations"]]:
            return jsonify({"error": "操作题不存在"}), 404
    f = request.files.get("file")
    if f is None or not f.filename:
        return jsonify({"error": "未选择文件"}), 400
    ext = f.filename.rsplit(".", 1)[-1].lower() if "." in f.filename else ""
    if ext not in ALLOWED_EXTENSIONS:
        return jsonify({"error": "不支持的文件类型，请上传 Word/Excel/PPT 文档或图片"}), 400
    folder = os.path.join(UPLOAD_DIR, paper_id)
    os.makedirs(folder, exist_ok=True)
    tmp_path = os.path.join(folder, ".upload-%s.tmp" % secrets.token_hex(8))
    moved = False
    try:
        f.save(tmp_path)                       # 锁外完成磁盘写入
        size = os.path.getsize(tmp_path)
        display = f.filename[:100]
        with _lock:
            paper = load_paper(paper_id)
            if paper is None:
                return jsonify({"error": "试卷不存在或已交卷"}), 404
            if not paper_usable(paper):
                return jsonify({"error": "考试已结束，无法上传"}), 400
            if op_id not in [op["op_id"] for op in paper["operations"]]:
                return jsonify({"error": "操作题不存在"}), 404
            files = _op_files(paper["uploads"].get(op_id))
            # 同名文件再次上传视为替换：删掉旧副本，避免重复堆叠
            kept = []
            for item in files:
                if item.get("display_name") == display:
                    try:
                        os.remove(os.path.join(folder, item["filename"]))
                    except OSError:
                        pass
                else:
                    kept.append(item)
            files = kept
            if len(files) >= MAX_FILES_PER_OP:
                return jsonify({"error": "本题最多上传 %d 个文件，请先删除多余文件" % MAX_FILES_PER_OP}), 400
            used = set(item["filename"] for item in files)
            stored = None
            seq = 1
            while seq <= MAX_FILES_PER_OP + 30:
                cand = "%s-%02d.%s" % (op_id, seq, ext)
                if cand not in used and not os.path.exists(os.path.join(folder, cand)):
                    stored = cand
                    break
                seq += 1
            if stored is None:
                return jsonify({"error": "文件数量过多，请先删除一些文件"}), 400
            os.replace(tmp_path, os.path.join(folder, stored))   # 同目录原子落位
            moved = True
            files.append({"filename": stored, "display_name": display, "size": size})
            paper["uploads"][op_id] = _upload_entry(files)
            save_paper(paper)
        return jsonify({"ok": True, "display_name": display, "count": len(files),
                        "files": [item["display_name"] for item in files]})
    except OSError:
        return jsonify({"error": "保存文件失败，请检查服务器磁盘空间"}), 500
    finally:
        if not moved:
            try:
                os.remove(tmp_path)
            except OSError:
                pass


@app.post("/exam/<paper_id>/upload/<op_id>/remove")
def remove_uploaded_file(paper_id, op_id):
    """删除本题已上传的某个文件（学生传错时自救，不放开整题清空）"""
    with _lock:
        paper = load_paper(paper_id)
        if paper is None:
            return jsonify({"error": "试卷不存在或已交卷"}), 404
        if not paper_usable(paper):
            return jsonify({"error": "考试已结束，无法修改"}), 400
        if op_id not in [op["op_id"] for op in paper["operations"]]:
            return jsonify({"error": "操作题不存在"}), 404
        data = request.get_json(silent=True) or {}
        name = str(data.get("display_name") or "")
        folder = os.path.join(UPLOAD_DIR, paper_id)
        files = _op_files(paper["uploads"].get(op_id))
        kept = []
        removed = False
        for item in files:
            if not removed and item.get("display_name") == name:
                try:
                    os.remove(os.path.join(folder, item["filename"]))
                except OSError:
                    pass
                removed = True
            else:
                kept.append(item)
        if not removed:
            return jsonify({"error": "未找到该文件"}), 404
        paper["uploads"][op_id] = _upload_entry(kept)
        save_paper(paper)
    return jsonify({"ok": True, "files": [item["display_name"] for item in kept]})


@app.get("/exam/<paper_id>/material/<op_id>")
def download_material(paper_id, op_id):
    if not re.fullmatch(r"[A-Za-z0-9-]{1,40}", op_id or ""):
        abort(404)
    paper = load_paper(paper_id)
    if paper is None or not paper_usable(paper):
        abort(404)
    for op in paper["operations"]:
        if op["op_id"] == op_id and op.get("attachment"):
            att = op["attachment"]
            path = os.path.join(MATERIAL_DIR, att.get("filename", ""))
            if att.get("filename") and os.path.exists(path):
                return send_from_directory(MATERIAL_DIR, att["filename"], as_attachment=True,
                                           download_name=att.get("display_name") or att["filename"])
    abort(404)


@app.get("/done/<record_id>")
def done_page(record_id):
    """交卷成功提示页：不显示分数、答案或试卷内容"""
    record = get_record(record_id)
    if record is None or not (record_granted(record_id) or is_admin()):
        flash("未找到交卷记录", "error")
        return redirect(url_for("index"))
    return render_template("done.html", record=record)


@app.get("/result/<record_id>")
def result_page(record_id):
    if not is_admin():
        return sealed_response()
    record = get_record(record_id)
    if record is None:
        flash("成绩记录不存在", "error")
        return redirect(url_for("admin_page"))
    ops = record.get("operations") or []
    op_sum = None
    if ops and all(op.get("score") is not None for op in ops):
        op_sum = round(sum(float(op["score"]) for op in ops), 1)
    return render_template("result.html", record=record, op_sum=op_sum,
                           uploaded_count=sum(1 for op in ops if op.get("filename")),
                           pass_score=CONFIG["exam"]["pass_score"])


@app.get("/review/<record_id>")
def review_page(record_id):
    if not is_admin():
        return sealed_response()
    record = get_record(record_id)
    if record is None:
        flash("成绩记录不存在", "error")
        return redirect(url_for("admin_page"))
    amap = {a["qid"]: a for a in record.get("answers", [])}
    return render_template("review.html", record=record, amap=amap)


@app.get("/records")
def records_page():
    if not is_admin():
        return sealed_response()
    records = [record_summary(r) for r in load_records()]
    return render_template("records.html", records=records, avg=0)


# ---------------------------------------------------------------- 教师后台

_login_fails = {}


def login_blocked(ip):
    now = time.time()
    fails = [t for t in _login_fails.get(ip, []) if now - t < 300]
    _login_fails[ip] = fails
    return len(fails) >= 5


def masked_exam_settings():
    """下发给前端的考试设置：换号口令只给"是否已设置"，不回传明文（后台会被投屏）"""
    exam = {k: v for k, v in CONFIG["exam"].items()}
    exam["switch_password_set"] = bool(exam.get("switch_password"))
    exam["switch_password"] = ""
    return exam


def masked_ai_settings():
    """下发给前端的 AI 设置：API Key 只回传是否已设置，绝不回显明文"""
    ai = CONFIG.get("ai") or {}
    return {
        "enabled": bool(ai.get("enabled")),
        "base_url": ai.get("base_url") or "",
        "model": ai.get("model") or "",
        "vision_model": ai.get("vision_model") or "",
        "timeout": int(ai.get("timeout") or 90),
        "api_key_set": bool(ai.get("api_key")),
    }


def admin_required_api():
    if not session.get("admin"):
        return jsonify({"error": "未登录，请先登录教师后台"}), 401
    if request.headers.get("X-CSRF-Token") != session.get("csrf"):
        return jsonify({"error": "令牌校验失败，请刷新页面"}), 403
    return None


@app.get("/admin")
def admin_page():
    if not session.get("admin"):
        return render_template("admin_login.html")
    if not session.get("csrf"):
        session["csrf"] = secrets.token_hex(16)
    settings = {"exam": masked_exam_settings(), "ai": masked_ai_settings()}
    return render_template("admin.html", modules=module_files(), csrf=session["csrf"],
                           settings=settings, state=load_exam_state())


@app.post("/admin/login")
def admin_login():
    ip = request.remote_addr or "local"
    if login_blocked(ip):
        flash("尝试次数过多，请 5 分钟后再试", "error")
        return redirect(url_for("admin_page"))
    if check_password(request.form.get("password", ""), str(CONFIG["admin_password"])):
        _login_fails.pop(ip, None)
        session["admin"] = True
        session["csrf"] = secrets.token_hex(16)
        return redirect(url_for("admin_page"))
    _login_fails.setdefault(ip, []).append(time.time())
    flash("密码错误", "error")
    return redirect(url_for("admin_page"))


@app.post("/admin/logout")
def admin_logout():
    session.pop("admin", None)
    session.pop("csrf", None)
    flash("已退出登录", "info")
    return redirect(url_for("admin_page"))


# ---- 班级与学生名单

def parse_student_text(text):
    rows, errors = [], []
    for i, raw in enumerate(text.splitlines(), 1):
        line = raw.strip().lstrip("﻿")
        if not line:
            continue
        norm = line.replace("，", ",").replace("\t", ",").replace("；", ",").replace(";", ",")
        parts = [p.strip() for p in re.split(r"[,\s]+", norm) if p.strip()]
        if not parts:
            continue
        if i == 1 and any(p in ("学号", "准考证号", "姓名", "班级") for p in parts):
            continue
        if len(parts) < 3:
            errors.append("第 %d 行缺少字段（学号,姓名,班级）：%s" % (i, line[:40]))
            continue
        sid, cls = parts[0], parts[-1]
        name = "".join(parts[1:-1])
        if not re.fullmatch(r"[A-Za-z0-9_-]{2,30}", sid):
            errors.append("第 %d 行学号不合法：%s" % (i, sid))
            continue
        if not name or not cls:
            errors.append("第 %d 行姓名或班级为空" % i)
            continue
        rows.append({"id": sid, "name": name[:20], "class": cls[:30]})
    return rows, errors


def import_student_rows(rows):
    data = load_students()
    by_id = {s["id"]: s for s in data["students"]}
    added = updated = 0
    classes_added = set()
    for row in rows:
        if row["id"] in by_id:
            by_id[row["id"]]["name"] = row["name"]
            by_id[row["id"]]["class"] = row["class"]
            updated += 1
        else:
            data["students"].append(row)
            by_id[row["id"]] = row
            added += 1
        if row["class"] not in data["classes"]:
            data["classes"].append(row["class"])
            classes_added.add(row["class"])
    save_students(data)
    return added, updated, sorted(classes_added)


@app.get("/api/admin/students")
def api_students():
    err = admin_required_api()
    if err:
        return err
    data = load_students()
    return jsonify({"classes": data["classes"], "students": data["students"],
                    "total": len(data["students"])})


@app.post("/api/admin/classes")
def api_add_class():
    err = admin_required_api()
    if err:
        return err
    name = (request.get_json(silent=True) or {}).get("name", "").strip()[:30]
    if not name:
        return jsonify({"error": "班级名称不能为空"}), 400
    data = load_students()
    if name in data["classes"]:
        return jsonify({"error": "该班级已存在"}), 400
    data["classes"].append(name)
    save_students(data)
    return jsonify({"ok": True, "classes": data["classes"]})


@app.post("/api/admin/classes/delete")
def api_delete_class():
    err = admin_required_api()
    if err:
        return err
    name = (request.get_json(silent=True) or {}).get("name", "")
    data = load_students()
    if any(s.get("class") == name for s in data["students"]):
        return jsonify({"error": "该班级下还有学生，请先移除学生"}), 400
    data["classes"] = [c for c in data["classes"] if c != name]
    save_students(data)
    return jsonify({"ok": True, "classes": data["classes"]})


@app.post("/api/admin/students/import")
def api_import_students():
    err = admin_required_api()
    if err:
        return err
    body = request.get_json(silent=True) or {}
    text = body.get("text") or ""
    if not text.strip():
        return jsonify({"error": "导入内容为空"}), 400
    rows, errors = parse_student_text(text)
    if not rows:
        return jsonify({"error": "没有可导入的有效数据", "errors": errors[:20]}), 400
    added, updated, classes_added = import_student_rows(rows)
    return jsonify({"ok": True, "added": added, "updated": updated,
                    "classes_added": classes_added, "errors": errors[:20]})


@app.post("/api/admin/students/import_file")
def api_import_students_file():
    err = admin_required_api()
    if err:
        return err
    f = request.files.get("file")
    if f is None or not f.filename:
        return jsonify({"error": "未选择文件"}), 400
    if not f.filename.lower().endswith((".csv", ".txt")):
        return jsonify({"error": "请上传 CSV 或 TXT 文件"}), 400
    raw = f.read(2 * 1024 * 1024)
    text = None
    for enc in ("utf-8-sig", "utf-8", "gbk"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        return jsonify({"error": "无法识别文件编码，请使用 UTF-8 或 GBK 保存的 CSV/TXT"}), 400
    rows, errors = parse_student_text(text)
    if not rows:
        return jsonify({"error": "没有可导入的有效数据", "errors": errors[:20]}), 400
    added, updated, classes_added = import_student_rows(rows)
    return jsonify({"ok": True, "added": added, "updated": updated,
                    "classes_added": classes_added, "errors": errors[:20]})


@app.delete("/api/admin/students/<student_id>")
def api_delete_student(student_id):
    err = admin_required_api()
    if err:
        return err
    data = load_students()
    before = len(data["students"])
    data["students"] = [s for s in data["students"] if s["id"] != student_id]
    if len(data["students"]) == before:
        return jsonify({"error": "学生不存在"}), 404
    save_students(data)
    return jsonify({"ok": True})


# ---- 试卷库（组卷保存的试卷，可保存多份并逐份发布）

@app.get("/api/admin/papers")
def api_papers():
    err = admin_required_api()
    if err:
        return err
    papers = sorted(load_papers(), key=lambda p: p.get("updated_at") or "", reverse=True)
    return jsonify({"papers": [paper_summary(p) for p in papers]})


@app.get("/api/admin/papers/<paper_id>")
def api_paper_detail(paper_id):
    err = admin_required_api()
    if err:
        return err
    paper = find_paper(paper_id)
    if paper is None:
        return jsonify({"error": "试卷不存在"}), 404
    return jsonify({"paper": paper, "summary": paper_summary(paper)})


def validate_score(v):
    try:
        s = round(float(v), 1)
    except (TypeError, ValueError):
        return None
    if not (0.5 <= s <= 100):
        return None
    return s


@app.post("/api/admin/papers")
def api_save_paper():
    err = admin_required_api()
    if err:
        return err
    if load_exam_state()["status"] == "running":
        return jsonify({"error": "考试进行中不可修改试卷，请先收卷"}), 400
    body = request.get_json(silent=True) or {}
    name = (body.get("name") or "").strip()[:50]
    if not name:
        return jsonify({"error": "请填写试卷名称"}), 400
    raw_theory = body.get("theory") or []
    raw_ops = body.get("operations") or []
    if not isinstance(raw_theory, list) or not isinstance(raw_ops, list):
        return jsonify({"error": "参数格式错误"}), 400
    if len(raw_theory) > 300 or len(raw_ops) > 60:
        return jsonify({"error": "题目数量过多"}), 400
    theory, ops = [], []
    for e in raw_theory:
        sid = str((e or {}).get("id") or "").strip()
        score = validate_score((e or {}).get("score"))
        if not sid or score is None:
            return jsonify({"error": "存在无效的理论题或分值（须 0.5~100）"}), 400
        theory.append({"id": sid, "score": score})
    for e in raw_ops:
        oid = str((e or {}).get("id") or "").strip()
        score = validate_score((e or {}).get("score"))
        if not oid or score is None:
            return jsonify({"error": "存在无效的实操题或分值（须 0.5~100）"}), 400
        ops.append({"id": oid, "score": score})
    _, _, missing = resolve_paper_entries({"theory": theory, "operations": ops})
    if missing:
        return jsonify({"error": "以下题目已不存在，请重新组卷：" + "、".join(missing[:10])}), 400
    with _lock:
        papers = load_papers()
        pid = (body.get("id") or "").strip()
        target = next((p for p in papers if p.get("id") == pid), None)
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        if target is None:
            target = {"id": uuid.uuid4().hex[:12], "name": name,
                      "theory": theory, "operations": ops, "updated_at": now}
            papers.append(target)
        else:
            target.update({"name": name, "theory": theory, "operations": ops, "updated_at": now})
        save_papers(papers)
    return jsonify({"ok": True, "paper": target, "summary": paper_summary(target)})


@app.delete("/api/admin/papers/<paper_id>")
def api_delete_paper(paper_id):
    err = admin_required_api()
    if err:
        return err
    state = load_exam_state()
    current = (state.get("paper") or {}).get("paper_id")
    if state["status"] == "running" and current == paper_id:
        return jsonify({"error": "该试卷正在考试中使用，不能删除"}), 400
    with _lock:
        papers = load_papers()
        after = [p for p in papers if p.get("id") != paper_id]
        if len(after) == len(papers):
            return jsonify({"error": "试卷不存在"}), 404
        save_papers(after)
    return jsonify({"ok": True})


@app.get("/admin/paper/preview")
def paper_preview():
    """试卷预览页（教师）：按保存的试卷渲染，可打印、可切换显示答案"""
    if not session.get("admin"):
        abort(401)
    pid = request.args.get("id", "")
    papers = sorted(load_papers(), key=lambda p: p.get("updated_at") or "", reverse=True)
    paper = find_paper(pid) if pid else (papers[0] if papers else None)
    if paper:
        theory, ops, missing = resolve_paper_entries(paper)
        title = paper.get("name") or DEFAULT_EXAM_STATE["title"]
    else:
        theory, ops, missing = [], [], []
        title = DEFAULT_EXAM_STATE["title"]
    theory_total = round(sum(float(q.get("score") or 0) for q in theory), 1)
    op_total = round(sum(float(o.get("score") or 0) for o in ops), 1)
    sections = []
    for t in TYPE_ORDER:
        items = [(q, float(q.get("score") or 0)) for q in theory if q["type"] == t]
        if items:
            sections.append({"label": TYPE_LABELS[t], "questions": items,
                             "points": round(sum(p for _, p in items), 1)})
    return render_template("paper_preview.html",
                           title=title,
                           duration=int(CONFIG["exam"]["duration_minutes"]),
                           theory_total=theory_total, op_total=op_total,
                           full_score=round(theory_total + op_total, 1),
                           theory_count=len(theory), op_count=len(ops),
                           paper_id=(paper or {}).get("id", ""),
                           sections=sections,
                           ops=[(o, float(o.get("score") or 0)) for o in ops],
                           missing=missing,
                           module_names={m["key"]: m["name"] for m in module_files()})


# ---- 考试发布与收卷

@app.get("/api/admin/exam/state")
def api_exam_state():
    err = admin_required_api()
    if err:
        return err
    state = load_exam_state()
    all_students = load_students()["students"]
    roster = state.get("student_roster")
    students = roster if isinstance(roster, list) else all_students
    records = [r for r in load_records() if r.get("session_id") == state.get("session_id")]
    open_papers = 0
    if os.path.isdir(EXAM_DIR):
        for name in os.listdir(EXAM_DIR):
            if not name.endswith(".json"):
                continue
            try:
                p = _read_json(os.path.join(EXAM_DIR, name))
                if p.get("session_id") == state.get("session_id"):
                    open_papers += 1
            except (OSError, ValueError):
                continue
    papers = sorted(load_papers(), key=lambda p: p.get("updated_at") or "", reverse=True)
    current = state.get("paper") or {}
    return jsonify({
        "state": state,
        "status_label": STATUS_LABELS.get(state["status"], state["status"]),
        "stats": {
            "students": len(students),
            "classes": len({s.get("class") for s in students if s.get("class")}),
            "submitted": len(records),
            "open_papers": open_papers,
            "pending_grade": sum(1 for r in records if not r.get("graded")),
        },
        "papers": [paper_summary(p) for p in papers],
        "current_paper": {"id": current.get("paper_id"),
                          "name": current.get("name")},
        "settings": masked_exam_settings(),
        "classes": sorted({s.get("class") for s in all_students if s.get("class")}),
    })


@app.post("/api/admin/exam/publish")
def api_publish_exam():
    err = admin_required_api()
    if err:
        return err
    body = request.get_json(silent=True) or {}
    paper_id = (body.get("paper_id") or "").strip()
    class_name = (body.get("class_name") or "").strip()
    state = load_exam_state()
    if state["status"] == "running":
        return jsonify({"error": "考试已在进行中，请先收卷"}), 400
    students = load_students()["students"]
    if not students:
        return jsonify({"error": "请先在“班级管理”中导入学生名单"}), 400
    classes = {s.get("class", "") for s in students if s.get("class")}
    if class_name and class_name not in classes:
        return jsonify({"error": "所选班级不存在，请刷新后重试"}), 400
    student_roster = [s for s in students
                      if not class_name or s.get("class") == class_name]
    if not student_roster:
        return jsonify({"error": "所选班级没有考生"}), 400
    paper = find_paper(paper_id)
    if paper is None:
        return jsonify({"error": "请先选择要发布的试卷（可到“选题组卷”中保存试卷）"}), 400
    theory, ops, missing = resolve_paper_entries(paper)
    if missing:
        return jsonify({"error": "试卷中有题目已被删除（%s），请重新编辑并保存试卷" % "、".join(missing[:8])}), 400
    if not theory and not ops:
        return jsonify({"error": "该试卷没有题目，请先编辑试卷"}), 400
    snapshot = {
        "paper_id": paper["id"],
        "name": paper.get("name", ""),
        "theory": [{k: q.get(k) for k in ("id", "type", "stem", "options", "answer",
                                          "explanation", "difficulty")} |
                   {"module": q["module"], "score": float(q["score"])}
                   for q in theory],
        "operations": [{k: o.get(k) for k in ("id", "title", "task", "requirements",
                                              "submit_type", "max_points", "attachment")} |
                       {"module": o["module"], "score": float(o["score"])}
                       for o in ops],
        "theory_weight": round(sum(float(q["score"]) for q in theory), 1),
        "operation_weight": round(sum(float(o["score"]) for o in ops), 1),
        "duration_minutes": int(CONFIG["exam"]["duration_minutes"]),
        "pass_score": int(CONFIG["exam"]["pass_score"]),
    }
    title = paper.get("name") or DEFAULT_EXAM_STATE["title"]
    with _lock:
        state.update({
            "status": "running",
            "session_id": uuid.uuid4().hex[:12],
            "title": title,
            "class_name": class_name,
            "published_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "closed_at": None,
            "student_roster": [
                {"id": s.get("id", ""), "name": s.get("name", ""),
                 "class": s.get("class", "")}
                for s in student_roster
            ],
            "paper": snapshot,
        })
        save_exam_state(state)
    clear_live()                       # 新场次开考，清掉上一场的监考心跳
    return jsonify({"ok": True, "state": state,
                    "counts": {"theory": len(theory), "operations": len(ops)},
                    "paper": paper_summary(paper)})


@app.post("/api/admin/exam/close")
def api_close_exam():
    err = admin_required_api()
    if err:
        return err
    state = load_exam_state()
    if state["status"] != "running":
        return jsonify({"error": "当前没有进行中的考试"}), 400
    auto_submitted = 0
    snapshot = {}
    with _lock:
        # 先留一份收卷时刻的监考快照，供考后复盘（谁刷新过、谁静默很久）
        snapshot = load_all_live(state["session_id"])
        if os.path.isdir(EXAM_DIR):
            for name in list(os.listdir(EXAM_DIR)):
                if not name.endswith(".json"):
                    continue
                try:
                    paper = _read_json(os.path.join(EXAM_DIR, name))
                except (OSError, ValueError):
                    continue
                if paper.get("session_id") == state["session_id"]:
                    finish_exam(paper, paper.get("answers") or {}, auto_closed=True)
                    remove_live(paper["id"])
                    auto_submitted += 1
        state.update({
            "status": "closed",
            "closed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        })
        save_exam_state(state)
        if snapshot:
            backup_dir = os.path.join(DATA_DIR, "backups")
            os.makedirs(backup_dir, exist_ok=True)
            atomic_write(os.path.join(backup_dir, "live-%s.json" % time.strftime("%Y%m%d-%H%M%S")),
                         {"session_id": state["session_id"],
                          "closed_at": state["closed_at"],
                          "students": list(snapshot.values())})
    return jsonify({"ok": True, "auto_submitted": auto_submitted, "state": state})


# ---- 实时监考（考场看板）

def _answered_in_record(rec):
    n = 0
    for a in rec.get("answers") or []:
        if a.get("user_answer") not in (None, "", [], {}):
            n += 1
    return n


def _ops_progress(paper=None, rec=None):
    """(已上传文件的题数, 实操题总数, 文件总数)"""
    if paper:
        uploads = paper.get("uploads") or {}
        ops = paper.get("operations") or []
        done = 0
        files = 0
        for op in ops:
            items = _op_files(uploads.get(op["op_id"]))
            if items:
                done += 1
                files += len(items)
        return done, len(ops), files
    if rec:
        ops = rec.get("operations") or []
        done = 0
        files = 0
        for op in ops:
            items = _op_files(op)
            if items:
                done += 1
                files += len(items)
        return done, len(ops), files
    return 0, 0, 0


def build_live_board():
    """把名单、进行中试卷、成绩记录、心跳文件、本机登记合到一张表里"""
    now = time.time()
    state = load_exam_state()
    session_id = state.get("session_id")
    roster = state.get("student_roster")
    students = roster if isinstance(roster, list) else load_students()["students"]

    exams = {}
    if os.path.isdir(EXAM_DIR):
        for name in os.listdir(EXAM_DIR):
            if not name.endswith(".json"):
                continue
            try:
                p = _read_json(os.path.join(EXAM_DIR, name))
            except (OSError, ValueError):
                continue
            if p.get("session_id") == session_id:
                exams[p.get("student_id")] = p

    records = {}
    for r in load_records():
        if r.get("session_id") == session_id:
            records.setdefault(r.get("student_id"), r)

    live = load_all_live(session_id)
    locks = load_ip_locks()["locks"]

    # 学号 → IP 集合；IP → 学号集合（同机多人 / 一人多机都靠这两张表反查）
    ips_of = {}
    for ip, lock in locks.items():
        sid = lock.get("student_id")
        if sid:
            ips_of.setdefault(sid, set()).add(ip)
    for st in live.values():
        if st.get("ip"):
            ips_of.setdefault(st.get("student_id"), set()).add(st["ip"])
    for r in records.values():
        if r.get("ip"):
            ips_of.setdefault(r.get("student_id"), set()).add(r["ip"])
    users_of = {}
    for sid, ip_set in ips_of.items():
        for ip in ip_set:
            users_of.setdefault(ip, set()).add(sid)

    switch_events = [e for e in load_switch_audit() if e.get("session_id") == session_id]
    ip_switched = {e.get("ip") for e in switch_events}

    rows = []
    for s in students:
        sid = s["id"]
        paper = exams.get(sid)
        rec = records.get(sid)
        st = live.get(paper["id"]) if paper else None

        ip_set = ips_of.get(sid) or set()
        ip = (st or {}).get("ip") or (rec or {}).get("ip") or (sorted(ip_set)[0] if ip_set else "")
        same_ip = sorted(x for x in users_of.get(ip, set()) if x != sid)

        if rec:
            status = "submitted"
        elif paper:
            rem = None
            if paper["duration_minutes"]:
                rem = paper["duration_minutes"] * 60 - (now - paper["started_at"])
            status = "overtime" if (rem is not None and rem < -EXAM_GRACE_SECONDS) else "examining"
        elif state.get("status") == "closed":
            status = "absent"
        else:
            status = "pending"

        remaining = None
        elapsed = 0
        if paper:
            elapsed = int(now - paper["started_at"])
            if paper["duration_minutes"]:
                remaining = int(paper["duration_minutes"] * 60 - (now - paper["started_at"]))
        elif rec:
            elapsed = int(rec.get("duration_used") or 0)

        silent = None
        if st and st.get("last_seen"):
            silent = int(now - float(st["last_seen"]))
        elif paper:
            silent = elapsed

        ops_done, ops_total, files = _ops_progress(paper, rec)
        answered = count_answered(paper) if paper else (_answered_in_record(rec) if rec else 0)
        total_q = paper.get("total", 0) if paper else (rec.get("total", 0) if rec else 0)

        rows.append({
            "student_id": sid, "name": s.get("name", ""), "class_name": s.get("class", ""),
            "status": status,
            "paper_id": paper["id"] if paper else "",
            "record_id": rec["id"] if rec else "",
            "ip": ip,
            "ips": sorted(ip_set),
            "multi_ip": len(ip_set) > 1,
            "same_ip": same_ip,
            "ip_switched": bool(ip and ip in ip_switched),
            "started_at": time.strftime("%H:%M:%S", time.localtime(paper["started_at"])) if paper else "",
            "elapsed": elapsed,
            "remaining": remaining,
            "answered": answered, "total_q": total_q,
            "ops_done": ops_done, "ops_total": ops_total, "files": files,
            "last_seen": (st or {}).get("last_seen_text", ""),
            "silent": silent,
            "online": bool(st and silent is not None and silent <= LIVE_ONLINE_SECONDS and not rec),
            "reloads": int((st or {}).get("reloads") or 0),
            "leaves": int((st or {}).get("leaves") or 0),
            "submitted_at": rec.get("created", "") if rec else "",
            "duration_used": int(rec.get("duration_used") or 0) if rec else None,
            "overtime": bool(rec.get("overtime")) if rec else False,
            "auto_closed": bool(rec.get("auto_closed")) if rec else False,
            "graded": rec.get("graded") if rec else None,
        })

    def cnt(key):
        return sum(1 for r in rows if r["status"] == key)

    stats = {
        "students": len(students),
        "examining": cnt("examining"),
        "submitted": cnt("submitted"),
        "pending": cnt("pending"),
        "absent": cnt("absent"),
        "overtime": cnt("overtime"),
        "online": sum(1 for r in rows if r["online"]),
        "silent": sum(1 for r in rows if r["status"] == "examining"
                      and r["silent"] is not None and r["silent"] > LIVE_SILENT_WARN_SECONDS),
        "same_ip": len([ip for ip, users in users_of.items() if len(users) > 1]),
        "switch_events": len(switch_events),
        "avg_used": round(sum(r["elapsed"] for r in rows if r["status"] in ("examining", "submitted")) / 60, 1)
        if any(r["status"] in ("examining", "submitted") for r in rows) else 0,
    }
    return {
        "session_id": session_id,
        "status": state.get("status"),
        "title": state.get("title", ""),
        "class_name": state.get("class_name", ""),
        "published_at": state.get("published_at", ""),
        "closed_at": state.get("closed_at", ""),
        "now": now,
        "stats": stats,
        "rows": rows,
        "switch_events": switch_events[:20],
        "heartbeat_seconds": LIVE_HEARTBEAT_SECONDS,
        "online_seconds": LIVE_ONLINE_SECONDS,
        "silent_warn_seconds": LIVE_SILENT_WARN_SECONDS,
    }


@app.get("/api/admin/live")
def api_live():
    err = admin_required_api()
    if err:
        return err
    return jsonify(build_live_board())


@app.post("/api/admin/live/<paper_id>/submit")
def api_live_submit(paper_id):
    """监考面板：对单个考生强制交卷（按已存答案判分）"""
    err = admin_required_api()
    if err:
        return err
    if not re.fullmatch(r"[0-9a-f]{12}", paper_id or ""):
        return jsonify({"error": "试卷不存在"}), 404
    with _lock:
        paper = load_paper(paper_id)
        if paper is None:
            return jsonify({"error": "该考生已交卷或试卷已不存在"}), 404
        # 这是教师机器在发请求，不能把教师 IP 记到学生头上，按本机登记表反查该考生的机器
        student_ip = ""
        for lock_ip, lock in load_ip_locks()["locks"].items():
            if lock.get("paper_id") == paper["id"]:
                student_ip = lock_ip
                break
        record = finish_exam(paper, paper.get("answers") or {}, auto_closed=True,
                             ip=student_ip or None)
        remove_live(paper_id)
        if student_ip:
            ip_lock_mark_submitted(student_ip, paper)
    return jsonify({"ok": True, "record_id": record["id"]})


@app.post("/api/admin/live/unlock")
def api_live_unlock():
    """监考面板：解除本机（IP）使用登记，机器故障或换座位时用"""
    err = admin_required_api()
    if err:
        return err
    body = request.get_json(silent=True) or {}
    ip = str(body.get("ip") or "").strip()
    sid = str(body.get("student_id") or "").strip()
    if not ip and not sid:
        return jsonify({"error": "请指定要解锁的机器或学号"}), 400
    with _lock:
        data = load_ip_locks()
        before = len(data["locks"])
        if ip:
            data["locks"].pop(ip, None)
        if sid:
            data["locks"] = {k: v for k, v in data["locks"].items()
                             if v.get("student_id") != sid}
        save_ip_locks(data)
        removed = before - len(data["locks"])
    return jsonify({"ok": True, "removed": removed})


# ---- 理论题库 CRUD

def validate_question(q):
    t = q.get("type")
    if t not in TYPE_ORDER:
        return "题型不合法"
    if not (q.get("stem") or "").strip():
        return "题干不能为空"
    opts = q.get("options") or []
    if t == "single":
        if len(opts) != 4 or any(not str(o).strip() for o in opts):
            return "单选题必须有 4 个非空选项"
        if q.get("answer") not in OPTION_LETTERS[:4]:
            return "单选题答案必须为 A~D"
    elif t == "multiple":
        if not (4 <= len(opts) <= 6) or any(not str(o).strip() for o in opts):
            return "多选题必须有 4~6 个非空选项"
        ans = q.get("answer")
        if (not isinstance(ans, list) or not (2 <= len(ans) <= len(opts))
                or any(a not in OPTION_LETTERS[:len(opts)] for a in ans)):
            return "多选题答案须为 2 个及以上的合法选项字母"
    elif t == "judge":
        opts = ["正确", "错误"]
        if q.get("answer") not in ("正确", "错误"):
            return "判断题答案须为“正确”或“错误”"
    else:
        ans = q.get("answer")
        ok = (isinstance(ans, str) and ans.strip()) or (
            isinstance(ans, list) and bool(ans) and all(str(a).strip() for a in ans))
        if not ok:
            return "填空题答案不能为空"
        opts = []
    try:
        if int(q.get("difficulty")) not in (1, 2, 3):
            return "难度须为 1~3"
    except (TypeError, ValueError):
        return "难度须为 1~3"
    return None


def normalize_question(q):
    t = q["type"]
    opts = ["正确", "错误"] if t == "judge" else ([] if t == "fill" else [str(o).strip() for o in q.get("options", [])])
    return {
        "module": q["module"], "type": t, "stem": (q.get("stem") or "").strip(),
        "options": opts, "answer": q.get("answer"),
        "explanation": (q.get("explanation") or "").strip(),
        "difficulty": int(q.get("difficulty")),
    }


def next_question_id(data, module):
    prefix = MODULE_PREFIX.get(module, "q")
    nums = []
    for q in data["questions"]:
        m = re.fullmatch(re.escape(prefix) + r"-(\d+)", q.get("id", ""))
        if m:
            nums.append(int(m.group(1)))
    return "%s-%03d" % (prefix, max(nums) + 1) if nums else "%s-001" % prefix


def find_question(qid):
    for m in module_files():
        try:
            data = load_module_questions(m["key"])
        except (OSError, ValueError):
            continue
        for q in data["questions"]:
            if q["id"] == qid:
                return m["key"], data, q
    return None, None, None


@app.get("/api/admin/questions")
def api_questions():
    err = admin_required_api()
    if err:
        return err
    module = request.args.get("module", "")
    qtype = request.args.get("type", "")
    kw = (request.args.get("q") or "").strip().lower()
    items = []
    for m in module_files():
        if module and m["key"] != module:
            continue
        try:
            data = load_module_questions(m["key"])
        except (OSError, ValueError):
            continue
        for q in data["questions"]:
            if qtype and q["type"] != qtype:
                continue
            if kw and kw not in (q.get("stem") or "").lower():
                continue
            qq = dict(q)
            qq["module_name"] = m["name"]
            items.append(qq)
    items.sort(key=lambda x: x["id"])
    return jsonify({"questions": items[:500], "total": len(items)})


@app.post("/api/admin/questions")
def api_create_question():
    err = admin_required_api()
    if err:
        return err
    q = request.get_json(silent=True) or {}
    q["module"] = q.get("module", "")
    if q["module"] not in [m["key"] for m in module_files()]:
        return jsonify({"error": "模块不合法"}), 400
    msg = validate_question(q)
    if msg:
        return jsonify({"error": msg}), 400
    with _lock:
        try:
            data = load_module_questions(q["module"])
        except (OSError, ValueError):
            return jsonify({"error": "题库文件读取失败"}), 500
        q = normalize_question(q)
        q["id"] = next_question_id(data, q["module"])
        data["questions"].append(q)
        save_module_questions(q["module"], data)
    return jsonify({"ok": True, "id": q["id"]})


@app.put("/api/admin/questions/<qid>")
def api_update_question(qid):
    err = admin_required_api()
    if err:
        return err
    body = request.get_json(silent=True) or {}
    with _lock:
        key, data, target = find_question(qid)
        if target is None:
            return jsonify({"error": "题目不存在"}), 404
        body["module"] = key
        msg = validate_question(body)
        if msg:
            return jsonify({"error": msg}), 400
        q = normalize_question(body)
        q["id"] = qid
        target.update(q)
        save_module_questions(key, data)
    return jsonify({"ok": True})


@app.delete("/api/admin/questions/<qid>")
def api_delete_question(qid):
    err = admin_required_api()
    if err:
        return err
    with _lock:
        key, data, target = find_question(qid)
        if target is None:
            return jsonify({"error": "题目不存在"}), 404
        data["questions"] = [q for q in data["questions"] if q["id"] != qid]
        save_module_questions(key, data)
    return jsonify({"ok": True})


# ---- 操作题库 CRUD（含素材附件）

def validate_operation(op):
    if not (op.get("title") or "").strip():
        return "标题不能为空"
    if not (op.get("task") or "").strip():
        return "任务要求不能为空"
    reqs = op.get("requirements") or []
    if not isinstance(reqs, list) or not reqs or any(not str(r).strip() for r in reqs):
        return "评分要点至少一条，每行一条"
    if op.get("submit_type") not in ("file", "screenshot"):
        return "提交类型不合法"
    try:
        if not (1 <= float(op.get("max_points")) <= 30):
            return "参考分值须为 1~30"
    except (TypeError, ValueError):
        return "参考分值不合法"
    return None


def normalize_operation(op):
    return {
        "module": op["module"], "title": (op.get("title") or "").strip(),
        "task": (op.get("task") or "").strip(),
        "requirements": [str(r).strip() for r in (op.get("requirements") or []) if str(r).strip()],
        "submit_type": op.get("submit_type", "file"),
        "max_points": float(op.get("max_points")),
    }


def next_operation_id(data, module):
    prefix = MODULE_PREFIX.get(module, "op")
    nums = []
    for op in data["operations"]:
        m = re.fullmatch(r"op-" + re.escape(prefix) + r"-(\d+)", op.get("id", ""))
        if m:
            nums.append(int(m.group(1)))
    return "op-%s-%03d" % (prefix, max(nums) + 1) if nums else "op-%s-001" % prefix


def find_operation(oid):
    for m in operation_modules():
        try:
            data = load_operations(m["key"])
        except (OSError, ValueError):
            continue
        for op in data["operations"]:
            if op["id"] == oid:
                return m["key"], data, op
    return None, None, None


def remove_material_file(attachment):
    filename = (attachment or {}).get("filename", "")
    if filename and re.fullmatch(r"[A-Za-z0-9_-]{1,60}\.[A-Za-z0-9]{1,8}", filename):
        try:
            os.remove(os.path.join(MATERIAL_DIR, filename))
        except OSError:
            pass


@app.get("/api/admin/operations")
def api_operations():
    err = admin_required_api()
    if err:
        return err
    module = request.args.get("module", "")
    kw = (request.args.get("q") or "").strip().lower()
    items = []
    for m in operation_modules():
        if module and m["key"] != module:
            continue
        try:
            data = load_operations(m["key"])
        except (OSError, ValueError):
            continue
        for op in data["operations"]:
            text = (op.get("title") or "") + (op.get("task") or "")
            if kw and kw not in text.lower():
                continue
            oo = dict(op)
            oo["module_name"] = m["name"]
            items.append(oo)
    items.sort(key=lambda x: x["id"])
    return jsonify({"operations": items[:500], "total": len(items)})


@app.post("/api/admin/operations")
def api_create_operation():
    err = admin_required_api()
    if err:
        return err
    op = request.get_json(silent=True) or {}
    op["module"] = op.get("module", "")
    if op["module"] not in [m["key"] for m in module_files()]:
        return jsonify({"error": "模块不合法"}), 400
    msg = validate_operation(op)
    if msg:
        return jsonify({"error": msg}), 400
    with _lock:
        path = os.path.join(OPERATION_DIR, op["module"] + ".json")
        if not os.path.exists(path):
            name = next((m["name"] for m in module_files() if m["key"] == op["module"]), op["module"])
            data = {"module": op["module"], "name": name, "operations": []}
        else:
            try:
                data = load_operations(op["module"])
            except (OSError, ValueError):
                return jsonify({"error": "题库文件读取失败"}), 500
        op = normalize_operation(op)
        op["id"] = next_operation_id(data, op["module"])
        data["operations"].append(op)
        save_operations(op["module"], data)
    return jsonify({"ok": True, "id": op["id"]})


@app.put("/api/admin/operations/<oid>")
def api_update_operation(oid):
    err = admin_required_api()
    if err:
        return err
    body = request.get_json(silent=True) or {}
    with _lock:
        key, data, target = find_operation(oid)
        if target is None:
            return jsonify({"error": "操作题不存在"}), 404
        body["module"] = key
        msg = validate_operation(body)
        if msg:
            return jsonify({"error": msg}), 400
        op = normalize_operation(body)
        op["id"] = oid
        if target.get("attachment"):
            op["attachment"] = target["attachment"]
        target.update(op)
        save_operations(key, data)
    return jsonify({"ok": True})


@app.delete("/api/admin/operations/<oid>")
def api_delete_operation(oid):
    err = admin_required_api()
    if err:
        return err
    with _lock:
        key, data, target = find_operation(oid)
        if target is None:
            return jsonify({"error": "操作题不存在"}), 404
        remove_material_file(target.get("attachment"))
        data["operations"] = [o for o in data["operations"] if o["id"] != oid]
        save_operations(key, data)
    return jsonify({"ok": True})


@app.post("/api/admin/operations/<oid>/material")
def api_upload_material(oid):
    err = admin_required_api()
    if err:
        return err
    f = request.files.get("file")
    if f is None or not f.filename:
        return jsonify({"error": "未选择文件"}), 400
    ext = f.filename.rsplit(".", 1)[-1].lower() if "." in f.filename else ""
    if ext not in MATERIAL_EXTENSIONS:
        return jsonify({"error": "素材类型不支持（支持压缩包、Office 文档、PDF、图片、文本）"}), 400
    with _lock:
        key, data, target = find_operation(oid)
        if target is None:
            return jsonify({"error": "操作题不存在"}), 404
        os.makedirs(MATERIAL_DIR, exist_ok=True)
        stored = oid + "." + ext
        remove_material_file(target.get("attachment"))
        for old in os.listdir(MATERIAL_DIR):
            if old.startswith(oid + "."):
                try:
                    os.remove(os.path.join(MATERIAL_DIR, old))
                except OSError:
                    pass
        f.save(os.path.join(MATERIAL_DIR, stored))
        target["attachment"] = {
            "filename": stored, "display_name": f.filename[:100],
            "size": os.path.getsize(os.path.join(MATERIAL_DIR, stored)),
        }
        save_operations(key, data)
    return jsonify({"ok": True, "attachment": target["attachment"]})


@app.delete("/api/admin/operations/<oid>/material")
def api_delete_material(oid):
    err = admin_required_api()
    if err:
        return err
    with _lock:
        key, data, target = find_operation(oid)
        if target is None:
            return jsonify({"error": "操作题不存在"}), 404
        remove_material_file(target.get("attachment"))
        target.pop("attachment", None)
        save_operations(key, data)
    return jsonify({"ok": True})


# ---- 成绩管理与统计

@app.get("/api/admin/records")
def api_records():
    err = admin_required_api()
    if err:
        return err
    kw = (request.args.get("q") or "").strip().lower()
    cls = request.args.get("class", "")
    session_id = request.args.get("session_id", "")
    items = [record_summary(r) for r in load_records()]
    if kw:
        items = [r for r in items
                 if kw in (r["name"] or "").lower() or kw in (r["student_id"] or "").lower()]
    if cls:
        items = [r for r in items if r.get("class_name") == cls]
    if session_id:
        items = [r for r in items if r.get("session_id") == session_id]
    return jsonify({"records": items[:500]})


@app.get("/api/admin/export/options")
def api_export_options():
    err = admin_required_api()
    if err:
        return err
    records = load_records()
    classes = {s.get("class", "") for s in load_students()["students"] if s.get("class")}
    classes.update(r.get("class_name", "") for r in records if r.get("class_name"))
    sessions = {}
    for record in records:
        sid = record.get("session_id")
        if sid:
            item = sessions.setdefault(sid, {
                "session_id": sid, "title": record.get("exam_title") or "考试",
                "published_at": "", "count": 0,
            })
            item["count"] += 1
    state = load_exam_state()
    sid = state.get("session_id")
    if sid:
        item = sessions.setdefault(sid, {
            "session_id": sid, "title": state.get("title") or "考试",
            "published_at": state.get("published_at") or "", "count": 0,
        })
        item["title"] = state.get("title") or item["title"]
        item["published_at"] = state.get("published_at") or item["published_at"]
    return jsonify({
        "classes": sorted(classes),
        "sessions": sorted(sessions.values(),
                           key=lambda x: (x.get("published_at") or "", x["session_id"]),
                           reverse=True),
    })


def _export_student_row(student, records, exams):
    sid = student.get("id", "")
    student_records = [r for r in records if r.get("student_id") == sid]
    student_exams = [p for p in exams if p.get("student_id") == sid]
    latest = student_records[0] if student_records else None
    status = "已交卷" if latest else ("考试中" if student_exams else "未交卷")
    return [
        sid, student.get("name", ""), student.get("class", ""),
        status, len(student_records),
        ";".join(r.get("id", "") for r in student_records),
        latest.get("exam_title", "") if latest else
        (student_exams[0].get("name", "") if student_exams else ""),
    ]


def _export_student_folder_name(student_id, name):
    def safe_component(value, fallback):
        value = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", str(value or ""))
        value = value.strip(" .")
        if not value:
            return fallback
        if re.match(r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?$", value, re.I):
            value = "_" + value
        return value

    return "%s_%s" % (
        safe_component(student_id, "未知学号"),
        safe_component(name, "未知姓名"),
    )


@app.get("/admin/export/candidates.zip")
def export_candidates_zip():
    if not session.get("admin"):
        abort(401)
    class_name = request.args.get("class", "").strip()
    session_id = request.args.get("session_id", "").strip()
    if not class_name and not session_id:
        abort(400, description="请选择班级或考试场次")

    all_records = load_records()
    records = [r for r in all_records
               if (not class_name or r.get("class_name") == class_name)
               and (not session_id or r.get("session_id") == session_id)]
    exams = []
    if os.path.isdir(EXAM_DIR):
        for name in os.listdir(EXAM_DIR):
            if not name.endswith(".json"):
                continue
            try:
                paper = _read_json(os.path.join(EXAM_DIR, name))
            except (OSError, ValueError):
                continue
            if ((not class_name or paper.get("class_name") == class_name)
                    and (not session_id or paper.get("session_id") == session_id)):
                exams.append(paper)

    state = load_exam_state()
    students_by_id = {}
    for student in load_students()["students"]:
        if not session_id and (not class_name or student.get("class") == class_name):
            students_by_id[student.get("id", "")] = {
                "id": student.get("id", ""), "name": student.get("name", ""),
                "class": student.get("class", ""),
            }
    if session_id and state.get("session_id") == session_id:
        for student in state.get("student_roster") or []:
            if not class_name or student.get("class") == class_name:
                students_by_id.setdefault(student.get("id", ""), dict(student))
    for record in records:
        students_by_id.setdefault(record.get("student_id", ""), {
            "id": record.get("student_id", ""), "name": record.get("name", ""),
            "class": record.get("class_name", ""),
        })
    for paper in exams:
        students_by_id.setdefault(paper.get("student_id", ""), {
            "id": paper.get("student_id", ""), "name": paper.get("student_name", ""),
            "class": paper.get("class_name", ""),
        })
    students = [student for student in students_by_id.values() if student.get("id")]
    if session_id and state.get("session_id") == session_id:
        roster_ids = {s.get("id") for s in state.get("student_roster") or []}
        records_ids = {r.get("student_id") for r in records}
        exams_ids = {p.get("student_id") for p in exams}
        students = [s for s in students
                    if s.get("id") in roster_ids | records_ids | exams_ids]

    output = tempfile.SpooledTemporaryFile(max_size=10 * 1024 * 1024, mode="w+b")
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        roster = io.StringIO(newline="")
        writer = csv.writer(roster)
        writer.writerow(["学号", "姓名", "班级", "状态", "交卷记录数", "记录编号", "考试名称"])
        for student in sorted(students, key=lambda x: (x.get("class", ""), x.get("id", ""))):
            writer.writerow(_export_student_row(student, records, exams))
        archive.writestr("考生清单.csv", "\ufeff" + roster.getvalue())

        record_csv = io.StringIO(newline="")
        writer = csv.writer(record_csv)
        writer.writerow(["记录编号", "场次编号", "考试名称", "学号", "姓名", "班级",
                         "理论分", "实操分", "总分", "是否及格", "答卷明细JSON",
                         "实操评分明细JSON"])
        for record in records:
            writer.writerow([
                record.get("id", ""), record.get("session_id", ""),
                record.get("exam_title", ""), record.get("student_id", ""),
                record.get("name", ""), record.get("class_name", ""),
                record.get("score", ""),
                sum(float(op.get("score") or 0) for op in record.get("operations") or []),
                record.get("final_score", ""),
                ("及格" if record.get("pass") else "不及格") if record.get("graded") else "待批改",
                json.dumps(record.get("answers") or [], ensure_ascii=False),
                json.dumps(record.get("operations") or [], ensure_ascii=False),
            ])
            record_id = record.get("id", "")
            if re.fullmatch(r"[0-9a-f]{12}", record_id or ""):
                archive.writestr("答卷记录/%s.json" % record_id,
                                 json.dumps(record, ensure_ascii=False, indent=2))
                for operation in record.get("operations") or []:
                    op_id = operation.get("op_id", "")
                    if not re.fullmatch(r"[A-Za-z0-9-]{1,40}", op_id or ""):
                        continue
                    for item in _op_files(operation):
                        filename = item.get("filename", "")
                        if (not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", filename or "")
                                or filename in (".", "..")):
                            continue
                        path = os.path.join(UPLOAD_DIR, record_id, filename)
                        if os.path.isfile(path):
                            student_folder = _export_student_folder_name(
                                record.get("student_id"), record.get("name"))
                            archive.write(path, "学生成果/%s/%s/%s/%s" %
                                          (student_folder, record_id, op_id, filename))

        archive.writestr("考试记录.csv", "\ufeff" + record_csv.getvalue())

        for paper in exams:
            paper_id = paper.get("id", "")
            if re.fullmatch(r"[0-9a-f]{12}", paper_id or ""):
                archive.writestr("进行中答卷/%s.json" % paper_id,
                                 json.dumps(paper, ensure_ascii=False, indent=2))
                folder = os.path.join(UPLOAD_DIR, paper_id)
                if os.path.isdir(folder):
                    student_folder = _export_student_folder_name(
                        paper.get("student_id"), paper.get("student_name"))
                    for filename in os.listdir(folder):
                        if (re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", filename)
                                and os.path.isfile(os.path.join(folder, filename))):
                            archive.write(os.path.join(folder, filename),
                                          "进行中成果/%s/%s/%s" %
                                          (student_folder, paper_id, filename))

        archive.writestr("说明.txt",
                         "本压缩包包含所选范围内的考生清单、完整交卷记录/答卷、"
                         "学生上传成果及进行中的答卷（如有）。请妥善保管。\r\n")
    output.seek(0)
    return send_file(output, mimetype="application/zip", as_attachment=True,
                     download_name="考生数据-%s.zip" % time.strftime("%Y%m%d-%H%M"))


@app.get("/api/admin/record/<record_id>")
def api_record_detail(record_id):
    err = admin_required_api()
    if err:
        return err
    record = get_record(record_id)
    if record is None:
        return jsonify({"error": "记录不存在"}), 404
    return jsonify({"record": record})


@app.post("/api/admin/record/<record_id>/grade")
def api_grade_record(record_id):
    err = admin_required_api()
    if err:
        return err
    with _lock:
        records = load_records()
        record = next((r for r in records if r["id"] == record_id), None)
        if record is None:
            return jsonify({"error": "记录不存在"}), 404
        payload = request.get_json(silent=True) or {}
        rubric_scores = payload.get("rubric_scores")
        scores = payload.get("scores") or {}
        if rubric_scores is not None and not isinstance(rubric_scores, dict):
            return jsonify({"error": "评分要点得分参数错误"}), 400
        if rubric_scores is None and not isinstance(scores, dict):
            return jsonify({"error": "参数错误"}), 400
        for op in record.get("operations") or []:
            if rubric_scores is not None:
                op_id = op.get("op_id")
                if op_id not in rubric_scores:
                    return jsonify({"error": "「%s」尚未提交逐条评分" % op.get("title", "")}), 400
                requirements = op.get("requirements") or []
                values = rubric_scores[op_id]
                if not isinstance(values, list) or len(values) != len(requirements):
                    return jsonify({"error": "「%s」评分要点数量不匹配" % op.get("title", "")}), 400
                try:
                    item_scores = [round(float(value), 1) for value in values]
                except (TypeError, ValueError):
                    return jsonify({"error": "「%s」有评分要点分数格式不正确" % op.get("title", "")}), 400
                if any(not (0 <= value <= float(op["max_points"])) for value in item_scores):
                    return jsonify({"error": "「%s」单项分数须在 0~%s 之间" %
                                    (op.get("title", ""), op["max_points"])}), 400
                total_score = round(sum(item_scores), 1)
                if total_score > float(op["max_points"]):
                    return jsonify({"error": "「%s」评分要点合计不能超过本题满分 %s 分" %
                                    (op.get("title", ""), op["max_points"])}), 400
                op["rubric_scores"] = item_scores
                op["score"] = total_score
                op["graded_by"] = "teacher"
                _mark_manual_confirmed(op)
            elif op["op_id"] in scores:
                try:
                    s = round(float(scores[op["op_id"]]), 1)
                except (TypeError, ValueError):
                    return jsonify({"error": "「%s」分数格式不正确" % op["title"]}), 400
                if not (0 <= s <= op["max_points"]):
                    return jsonify({"error": "「%s」分数须在 0~%s 之间" % (op["title"], op["max_points"])}), 400
                op["score"] = s
                op["graded_by"] = "teacher"
                _mark_manual_confirmed(op)
                op.pop("rubric_scores", None)
        recalc_record(record)
        save_records(records)
    return jsonify({"ok": True, "final_score": record["final_score"], "graded": record["graded"]})


# ---------------------------------------------------------------- AI 阅卷预评
# 设计要点：
#   1) AI 调用是慢网络操作，绝不在全局 _lock 内进行；只在读快照和写回分数时短暂加锁。
#   2) 所有 AI 分数都写入 op["rubric_scores"] / op["score"]，并附 op["ai_grade"] 记录模型与理由；
#      教师保存批改时会把 graded_by 改成 teacher，分数可随时手动修正。
#   3) 整班/整学生批量用后台线程 + data/ai_jobs/<id>.json 记录进度，前端轮询，单进程内串行执行。

AI_JOB_DIR = os.path.join(DATA_DIR, "ai_jobs")
_ai_jobs = {}          # job_id -> {"cancel": bool}  正在本进程运行的任务
_ai_job_lock = threading.Lock()


def _ai_job_path(job_id):
    return os.path.join(AI_JOB_DIR, job_id + ".json")


def _save_ai_job(job):
    os.makedirs(AI_JOB_DIR, exist_ok=True)
    with _ai_job_lock:
        atomic_write(_ai_job_path(job["id"]), job)


def _load_ai_job(job_id):
    with _ai_job_lock:
        path = _ai_job_path(job_id)
        if not os.path.exists(path):
            return None
        try:
            return _read_json(path)
        except (OSError, ValueError):
            return None


def _job_public(job):
    items = []
    for it in job.get("items") or []:
        if it.get("status") == "failed":
            items.append({"student": it.get("student") or "", "title": it.get("title") or "",
                          "status": it.get("status"), "error": it.get("error") or ""})
    return {"id": job.get("id"), "scope": job.get("scope"), "status": job.get("status"),
            "created": job.get("created"), "total": job.get("total", 0), "done": job.get("done", 0),
            "ok_count": job.get("ok_count", 0), "failed_count": job.get("failed_count", 0),
            "skipped": job.get("skipped", 0), "zero_count": job.get("zero_count", 0),
            "no_file_count": job.get("no_file_count", 0),
            "manual_count": job.get("manual_count", 0),
            "current": job.get("current") or "", "failed": items}


def _apply_ai_grade_to_op(op, result):
    op["rubric_scores"] = result["scores"]
    op["score"] = result["total"]
    op["graded_by"] = "ai"
    op["ai_grade"] = {
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "model": result.get("model", ""),
        "ok": True,
        "scores": result["scores"],
        "reasons": result.get("reasons", []),
        "summary": result.get("summary", ""),
        "notes": result.get("notes", []),
        "auto_zero": bool(result.get("auto_zero")),
        "manual_review": result.get("manual_review", []),
        "needs_manual": bool(result.get("needs_manual")),
        "confirmed": False,
    }


def _zero_result(op):
    """未上传成果文件的题目直接判 0 分，不调用 AI"""
    reqs = op.get("requirements") or []
    return {"scores": [0 for _ in reqs], "total": 0,
            "reasons": ["未上传成果文件，本题记 0 分"] * len(reqs),
            "summary": "学生未上传成果文件，自动记 0 分", "model": "无（未上传文件）",
            "notes": [], "auto_zero": True}


def _run_ai_job(job_id):
    job = _load_ai_job(job_id)
    if job is None:
        return
    ai_cfg = dict(CONFIG.get("ai") or {})
    cancelled = False
    for item in job.get("items") or []:
        with _ai_job_lock:
            if (_ai_jobs.get(job_id) or {}).get("cancel"):
                cancelled = True
        if cancelled:
            break
        job["current"] = "%s · %s" % (item.get("student") or item.get("record_id"), item.get("title") or "")
        _save_ai_job(job)
        try:
            with _lock:
                record = get_record(item["record_id"])
                op = None
                if record is not None:
                    op = next((o for o in record.get("operations") or []
                               if o.get("op_id") == item["op_id"]), None)
                snapshot_record = {"id": record.get("id")} if record else None
                snapshot_op = json.loads(json.dumps(op)) if op else None
            if snapshot_record is None or snapshot_op is None:
                raise ai_grade.AIGradeError("记录或题目已被删除")
            if _op_files(snapshot_op):
                result = ai_grade.grade_operation(snapshot_record, snapshot_op, UPLOAD_DIR, ai_cfg)
            else:
                result = _zero_result(snapshot_op)
            with _lock:
                records = load_records()
                rec = next((r for r in records if r.get("id") == item["record_id"]), None)
                target = None
                if rec is not None:
                    target = next((o for o in rec.get("operations") or []
                                   if o.get("op_id") == item["op_id"]), None)
                if rec is None or target is None:
                    raise ai_grade.AIGradeError("记录已被删除")
                _apply_ai_grade_to_op(target, result)
                recalc_record(rec)
                save_records(records)
            item["status"] = "done"
            item["score"] = result["total"]
            item["auto_zero"] = bool(result.get("auto_zero"))
            job["ok_count"] = int(job.get("ok_count") or 0) + 1
            if result.get("auto_zero"):
                job["zero_count"] = int(job.get("zero_count") or 0) + 1
            if result.get("needs_manual"):
                job["manual_count"] = int(job.get("manual_count") or 0) + 1
        except Exception as exc:
            item["status"] = "failed"
            item["error"] = str(exc)
            job["failed_count"] = int(job.get("failed_count") or 0) + 1
        job["done"] = int(job.get("done") or 0) + 1
        _save_ai_job(job)
    job["status"] = "cancelled" if cancelled else "done"
    job["current"] = ""
    _save_ai_job(job)
    with _ai_job_lock:
        _ai_jobs.pop(job_id, None)


@app.post("/api/admin/ai/config")
def api_ai_config():
    err = admin_required_api()
    if err:
        return err
    body = request.get_json(silent=True) or {}
    with _lock:
        ai = CONFIG.setdefault("ai", {})
        if "enabled" in body:
            ai["enabled"] = bool(body.get("enabled"))
        if "base_url" in body:
            base = str(body.get("base_url") or "").strip()
            if base and not re.match(r"^https?://", base):
                return jsonify({"error": "API 地址必须以 http:// 或 https:// 开头"}), 400
            ai["base_url"] = base
        if "model" in body:
            model = str(body.get("model") or "").strip()
            if len(model) > 80:
                return jsonify({"error": "模型名称过长"}), 400
            ai["model"] = model
        if "vision_model" in body:
            vm = str(body.get("vision_model") or "").strip()
            if len(vm) > 80:
                return jsonify({"error": "视觉模型名称过长"}), 400
            ai["vision_model"] = vm
        if "timeout" in body:
            try:
                timeout = int(body.get("timeout"))
            except (TypeError, ValueError):
                return jsonify({"error": "超时时间必须是整数秒"}), 400
            if not (10 <= timeout <= 300):
                return jsonify({"error": "超时时间需在 10~300 秒之间"}), 400
            ai["timeout"] = timeout
        api_key = body.get("api_key")
        if isinstance(api_key, str) and api_key.strip():
            ai["api_key"] = api_key.strip()
        if body.get("clear_api_key"):
            ai["api_key"] = ""
        save_config(CONFIG)
    return jsonify({"ok": True, "ai": masked_ai_settings()})


@app.post("/api/admin/ai/models")
def api_ai_models():
    """根据当前填写的 API 地址与 Key 拉取可用模型列表（Key 留空则用已保存的）"""
    err = admin_required_api()
    if err:
        return err
    body = request.get_json(silent=True) or {}
    base_url = str(body.get("base_url") or "").strip()
    api_key = str(body.get("api_key") or "").strip()
    with _lock:
        ai_cfg = dict(CONFIG.get("ai") or {})
    if not base_url:
        base_url = str(ai_cfg.get("base_url") or "").strip()
    if not api_key:
        api_key = str(ai_cfg.get("api_key") or "").strip()
    if not base_url:
        return jsonify({"error": "请先填写 API 地址（Base URL）"}), 400
    if not re.match(r"^https?://", base_url):
        return jsonify({"error": "API 地址必须以 http:// 或 https:// 开头"}), 400
    try:
        models = ai_grade.list_models(ai_cfg, base_url=base_url, api_key=api_key)
    except ai_grade.AIGradeError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"ok": True, "models": models, "count": len(models)})


@app.post("/api/admin/ai/grade-op")
def api_ai_grade_op():
    """单题同步 AI 预评：返回更新后的分数与理由，由教师核对后保存/修改"""
    err = admin_required_api()
    if err:
        return err
    body = request.get_json(silent=True) or {}
    record_id = str(body.get("record_id") or "")
    op_id = str(body.get("op_id") or "")
    if not re.fullmatch(r"[0-9a-f]{12}", record_id) or not re.fullmatch(r"[A-Za-z0-9-]{1,40}", op_id):
        return jsonify({"error": "参数不合法"}), 400
    ai_cfg = dict(CONFIG.get("ai") or {})
    if not ai_grade.is_configured(ai_cfg):
        return jsonify({"error": "尚未配置 AI：请在“系统设置 → AI 阅卷设置”中填写 API Key、模型并勾选启用"}), 400
    with _lock:
        record = get_record(record_id)
        op = None
        if record is not None:
            op = next((o for o in record.get("operations") or [] if o.get("op_id") == op_id), None)
        snapshot_record = {"id": record.get("id")} if record else None
        snapshot_op = json.loads(json.dumps(op)) if op else None
    if snapshot_record is None:
        return jsonify({"error": "记录不存在"}), 404
    if snapshot_op is None:
        return jsonify({"error": "题目不存在"}), 404
    if _op_files(snapshot_op):
        try:
            result = ai_grade.grade_operation(snapshot_record, snapshot_op, UPLOAD_DIR, ai_cfg)
        except ai_grade.AIGradeError as exc:
            return jsonify({"error": str(exc)}), 400
    else:
        result = _zero_result(snapshot_op)
    with _lock:
        records = load_records()
        rec = next((r for r in records if r.get("id") == record_id), None)
        target = None
        if rec is not None:
            target = next((o for o in rec.get("operations") or [] if o.get("op_id") == op_id), None)
        if rec is None or target is None:
            return jsonify({"error": "记录已被删除"}), 404
        _apply_ai_grade_to_op(target, result)
        recalc_record(rec)
        save_records(records)
        payload = {"ok": True, "score": target["score"], "rubric_scores": target["rubric_scores"],
                   "ai_grade": target["ai_grade"], "auto_zero": bool(target["ai_grade"].get("auto_zero")),
                   "needs_manual": bool(target["ai_grade"].get("needs_manual")),
                   "final_score": rec.get("final_score"), "graded": rec.get("graded")}
    return jsonify(payload)


@app.post("/api/admin/ai/jobs")
def api_ai_job_create():
    err = admin_required_api()
    if err:
        return err
    ai_cfg = dict(CONFIG.get("ai") or {})
    if not ai_grade.is_configured(ai_cfg):
        return jsonify({"error": "尚未配置 AI：请在“系统设置 → AI 阅卷设置”中填写 API Key、模型并勾选启用"}), 400
    body = request.get_json(silent=True) or {}
    scope = body.get("scope")
    overwrite = bool(body.get("overwrite"))
    record_id = str(body.get("record_id") or "")
    session_id = str(body.get("session_id") or "").strip()
    class_name = str(body.get("class_name") or "").strip()
    if scope == "record":
        if not re.fullmatch(r"[0-9a-f]{12}", record_id):
            return jsonify({"error": "记录参数不合法"}), 400
    elif scope == "class":
        if not session_id and not class_name:
            return jsonify({"error": "请先选择班级或考试场次"}), 400
    else:
        return jsonify({"error": "不支持的预评范围"}), 400
    with _lock:
        all_records = load_records()
    if scope == "record":
        selected = [r for r in all_records if r.get("id") == record_id]
        if not selected:
            return jsonify({"error": "记录不存在"}), 404
    else:
        selected = []
        for r in all_records:
            if session_id and r.get("session_id") != session_id:
                continue
            if class_name and r.get("class_name") != class_name:
                continue
            selected.append(r)
    tasks, skipped = [], 0
    for r in selected:
        for op in r.get("operations") or []:
            if not overwrite and op.get("score") is not None:
                skipped += 1
                continue
            tasks.append({"record_id": r.get("id"), "op_id": op.get("op_id"),
                          "student": r.get("name") or "", "student_id": r.get("student_id") or "",
                          "title": op.get("title") or "",
                          "no_file": not bool(_op_files(op)),
                          "status": "pending", "score": None, "error": ""})
    if not tasks:
        return jsonify({"error": "没有可预评的题目（可能都已有分数）"}), 400
    no_file_count = sum(1 for t in tasks if t.get("no_file"))
    job = {"id": uuid.uuid4().hex[:12], "scope": scope, "created": time.strftime("%Y-%m-%d %H:%M:%S"),
           "status": "running", "total": len(tasks), "done": 0, "ok_count": 0,
           "failed_count": 0, "zero_count": 0, "no_file_count": no_file_count,
           "manual_count": 0, "skipped": skipped, "current": "", "items": tasks}
    _save_ai_job(job)
    with _ai_job_lock:
        _ai_jobs[job["id"]] = {"cancel": False}
    thread = threading.Thread(target=_run_ai_job, args=(job["id"],), daemon=True)
    thread.start()
    return jsonify({"ok": True, "job": _job_public(job)})


@app.get("/api/admin/ai/jobs/<job_id>")
def api_ai_job_get(job_id):
    err = admin_required_api()
    if err:
        return err
    if not re.fullmatch(r"[0-9a-f]{12}", job_id or ""):
        return jsonify({"error": "任务不存在"}), 404
    job = _load_ai_job(job_id)
    if job is None:
        return jsonify({"error": "任务不存在"}), 404
    if job.get("status") == "running":
        with _ai_job_lock:
            alive = job_id in _ai_jobs
        if not alive:
            job["status"] = "interrupted"
            job["current"] = ""
            _save_ai_job(job)
    return jsonify({"job": _job_public(job)})


@app.post("/api/admin/ai/jobs/<job_id>/cancel")
def api_ai_job_cancel(job_id):
    err = admin_required_api()
    if err:
        return err
    if not re.fullmatch(r"[0-9a-f]{12}", job_id or ""):
        return jsonify({"error": "任务不存在"}), 404
    with _ai_job_lock:
        if job_id in _ai_jobs:
            _ai_jobs[job_id]["cancel"] = True
            return jsonify({"ok": True})
    job = _load_ai_job(job_id)
    if job is None:
        return jsonify({"error": "任务不存在"}), 404
    return jsonify({"ok": True, "note": "任务已不在运行"})


@app.post("/api/admin/record/<record_id>/delete")
def api_delete_record(record_id):
    err = admin_required_api()
    if err:
        return err
    # 必须先校验 id 形态：record_id 直接拼进 rmtree 路径，传 ".." 会删掉整个 data 目录
    if not re.fullmatch(r"[0-9a-f]{12}", record_id or ""):
        return jsonify({"error": "记录不存在"}), 404
    with _lock:
        save_records([r for r in load_records() if r["id"] != record_id])
    shutil.rmtree(os.path.join(UPLOAD_DIR, record_id), ignore_errors=True)
    return jsonify({"ok": True})


def _find_upload(record_id, op_id, index=0):
    if not re.fullmatch(r"[0-9a-f]{12}", record_id or "") or not re.fullmatch(r"[A-Za-z0-9-]{1,40}", op_id or ""):
        return None
    record = get_record(record_id)
    if record is None:
        return None
    for op in record.get("operations") or []:
        if op["op_id"] != op_id:
            continue
        files = _op_files(op)
        if 0 <= index < len(files):
            item = files[index]
            folder = os.path.join(UPLOAD_DIR, record_id)
            if item.get("filename") and os.path.exists(os.path.join(folder, item["filename"])):
                return item, folder
    return None


@app.get("/admin/upload/<record_id>/<op_id>")
@app.get("/admin/upload/<record_id>/<op_id>/<int:index>")
def download_upload(record_id, op_id, index=0):
    if not session.get("admin"):
        abort(401)
    found = _find_upload(record_id, op_id, index)
    if found is None:
        abort(404)
    op, folder = found
    return send_from_directory(folder, op["filename"], as_attachment=True,
                               download_name=op.get("display_name") or op["filename"])


@app.get("/admin/preview/<record_id>/<op_id>")
@app.get("/admin/preview/<record_id>/<op_id>/<int:index>")
def preview_upload(record_id, op_id, index=0):
    """批改时在线预览学生成果：图片与 PDF 直接显示，其余类型建议下载后查看"""
    if not session.get("admin"):
        abort(401)
    found = _find_upload(record_id, op_id, index)
    if found is None:
        abort(404)
    op, folder = found
    return send_from_directory(folder, op["filename"], as_attachment=False,
                               download_name=op.get("display_name") or op["filename"])


@app.post("/api/admin/open/<record_id>/<op_id>")
@app.post("/api/admin/open/<record_id>/<op_id>/<int:index>")
def open_upload(record_id, op_id, index=0):
    """批改时用本机默认程序（Word/Excel/PowerPoint/看图软件）直接打开学生成果"""
    err = admin_required_api()
    if err:
        return err
    found = _find_upload(record_id, op_id, index)
    if found is None:
        return jsonify({"error": "文件不存在"}), 404
    op, folder = found
    src = os.path.join(folder, op["filename"])
    ext = op["filename"].rsplit(".", 1)[-1].lower() if "." in op["filename"] else ""
    if ext not in ALLOWED_EXTENSIONS:
        return jsonify({"error": "不支持打开该类型文件"}), 400
    safe_name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", op.get("display_name") or "")
    safe_name = safe_name.strip()[:80]
    base, _ext = os.path.splitext(safe_name)
    safe_name = (base or "学生成果") + "." + ext
    dest_dir = os.path.join(OPENED_DIR, record_id)
    try:
        os.makedirs(dest_dir, exist_ok=True)
        dest = os.path.join(dest_dir, safe_name)
        shutil.copyfile(src, dest)
    except OSError as e:
        return jsonify({"error": "准备文件失败：%s" % e}), 500
    try:
        os.startfile(dest)
    except AttributeError:
        return jsonify({"error": "当前操作系统不支持直接打开，请下载后查看"}), 500
    except OSError as e:
        return jsonify({"error": "无法在本机打开该文件，请确认已安装对应的 Word/Excel/PowerPoint 或看图软件（%s）" % e}), 500
    return jsonify({"ok": True, "filename": safe_name})


@app.get("/admin/export/records.csv")
def export_records_csv():
    if not session.get("admin"):
        abort(401)
    rows = [record_summary(r) for r in load_records()]
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["学号", "姓名", "班级", "理论分", "实操分", "总分", "及格", "状态",
                     "交卷时间", "用时(分钟)"])
    for r in rows:
        status = "已完成" if r["graded"] else "待批改"
        writer.writerow([
            r["student_id"], r["name"], r["class_name"], r["score"],
            r["op_sum"] if r["op_sum"] is not None else "",
            r["final_score"] if r["final_score"] is not None else "",
            ("及格" if r["pass"] else "不及格") if r["graded"] else "",
            ("自动收卷" if r["auto_closed"] else status),
            r["created"], round(r["duration_used"] / 60, 1),
        ])
    data = ("﻿" + buf.getvalue()).encode("utf-8")
    return send_file(io.BytesIO(data), mimetype="text/csv", as_attachment=True,
                     download_name="考试成绩-%s.csv" % time.strftime("%Y%m%d-%H%M"))


@app.get("/api/admin/stats")
def api_stats():
    err = admin_required_api()
    if err:
        return err
    bank = []
    for m in module_files():
        try:
            data = load_module_questions(m["key"])
        except (OSError, ValueError):
            continue
        by_type = {}
        for q in data["questions"]:
            by_type[q["type"]] = by_type.get(q["type"], 0) + 1
        ops_count = 0
        op_path = os.path.join(OPERATION_DIR, m["key"] + ".json")
        if os.path.exists(op_path):
            try:
                ops_count = len(load_operations(m["key"])["operations"])
            except (OSError, ValueError, KeyError):
                ops_count = 0
        bank.append({"key": m["key"], "name": m["name"],
                     "total": len(data["questions"]), "by_type": by_type,
                     "ops": ops_count})
    summaries = [record_summary(r) for r in load_records()]
    graded = [r for r in summaries if r["graded"]]
    students = load_students()["students"]
    by_class = {}
    for s in students:
        by_class.setdefault(s.get("class", ""), {"students": 0, "submitted": 0, "scores": []})
        by_class[s.get("class", "")]["students"] += 1
    for r in summaries:
        cls = r.get("class_name", "")
        info = by_class.setdefault(cls, {"students": 0, "submitted": 0, "scores": []})
        info["submitted"] += 1
        if r["graded"]:
            info["scores"].append(r["final_score"])
    class_stats = []
    for cls in sorted(by_class):
        info = by_class[cls]
        class_stats.append({
            "class_name": cls or "（未分班）",
            "students": info["students"], "submitted": info["submitted"],
            "avg_final": round(sum(info["scores"]) / len(info["scores"]), 1) if info["scores"] else None,
        })
    return jsonify({
        "bank": bank,
        "class_stats": class_stats,
        "records_count": len(summaries),
        "student_count": len(students),
        "avg_theory": round(sum(r["score"] for r in summaries) / len(summaries), 1) if summaries else 0,
        "graded_count": len(graded),
        "avg_final": round(sum(r["final_score"] for r in graded) / len(graded), 1) if graded else 0,
        "pass_rate": round(100 * sum(1 for r in graded if r["pass"]) / len(graded), 1) if graded else 0,
        "pending_count": len(summaries) - len(graded),
    })


@app.post("/api/admin/config")
def api_config():
    err = admin_required_api()
    if err:
        return err
    if load_exam_state()["status"] == "running":
        return jsonify({"error": "考试进行中不可修改设置，请先收卷"}), 400
    body = request.get_json(silent=True) or {}
    try:
        duration = int(body.get("duration_minutes", CONFIG["exam"]["duration_minutes"]))
        pass_score = int(body.get("pass_score", CONFIG["exam"]["pass_score"]))
        theory_weight = int(body.get("theory_weight", CONFIG["exam"]["theory_weight"]))
        op_weight = int(body.get("operation_weight", CONFIG["exam"]["operation_weight"]))
        if not (10 <= duration <= 240):
            raise ValueError
        if not (1 <= pass_score <= 100):
            raise ValueError
        if not (0 <= theory_weight <= 100) or not (0 <= op_weight <= 100):
            raise ValueError
    except (TypeError, ValueError):
        return jsonify({"error": "设置数值不合法"}), 400
    new_pwd = (body.get("new_password") or "").strip()
    switch_pwd = (body.get("switch_password") or "").strip()
    if switch_pwd and len(switch_pwd) < 4:
        return jsonify({"error": "换号确认口令至少 4 位"}), 400
    if new_pwd:
        if not check_password(body.get("current_password") or "", str(CONFIG["admin_password"])):
            return jsonify({"error": "当前密码错误"}), 400
        if len(new_pwd) < 4:
            return jsonify({"error": "新密码至少 4 位"}), 400
    with _lock:
        CONFIG["exam"]["duration_minutes"] = duration
        CONFIG["exam"]["pass_score"] = pass_score
        CONFIG["exam"]["theory_weight"] = theory_weight
        CONFIG["exam"]["operation_weight"] = op_weight
        if switch_pwd:
            CONFIG["exam"]["switch_password"] = switch_pwd
        if new_pwd:
            CONFIG["admin_password"] = hash_password(new_pwd)
        save_config(CONFIG)
    return jsonify({"ok": True})


@app.errorhandler(413)
def too_large(e):
    if request.path.startswith("/exam/") or "/api/admin/" in request.path:
        return jsonify({"error": "上传文件过大（上限 50MB）"}), 413
    return render_template("error.html", message="上传文件过大（上限 50MB）"), 413


# ---------------------------------------------------------------- 启动

def cleanup_stale_files():
    now = time.time()
    for name in os.listdir(EXAM_DIR):
        path = os.path.join(EXAM_DIR, name)
        try:
            if name.endswith(".json") and now - os.path.getmtime(path) > 86400:
                os.remove(path)
            elif name.endswith(".tmp"):
                os.remove(path)
        except OSError:
            pass
    for extra in (RECORDS_FILE, STUDENTS_FILE, EXAM_STATE_FILE, PAPERS_FILE):
        if os.path.exists(extra + ".tmp"):
            try:
                os.remove(extra + ".tmp")
            except OSError:
                pass
    # 清理 7 天前的“本机打开”副本
    if os.path.isdir(OPENED_DIR):
        for name in os.listdir(OPENED_DIR):
            path = os.path.join(OPENED_DIR, name)
            try:
                if now - os.path.getmtime(path) > 7 * 86400:
                    shutil.rmtree(path, ignore_errors=True)
            except OSError:
                pass
    # 清理 1 天前的监考心跳（上一场留下的残留；进行中的心跳会不断刷新 mtime）
    if os.path.isdir(LIVE_DIR):
        for name in os.listdir(LIVE_DIR):
            path = os.path.join(LIVE_DIR, name)
            try:
                if now - os.path.getmtime(path) > 86400:
                    os.remove(path)
            except OSError:
                pass


def open_browser_when_ready(url="http://127.0.0.1:%d" % PORT, timeout=15.0):
    import socket

    def _open(target):
        try:
            os.startfile(target)
            return True
        except (AttributeError, OSError):
            pass
        try:
            import webbrowser
            return webbrowser.open(target)
        except Exception:
            return False

    deadline = time.time() + timeout
    while time.time() < deadline:
        s = socket.socket()
        try:
            s.settimeout(0.5)
            s.connect(("127.0.0.1", PORT))
            s.close()
            _open(url)
            return
        except OSError:
            time.sleep(0.3)
        finally:
            try:
                s.close()
            except OSError:
                pass


def get_lan_ipv4_addresses():
    import socket

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 80))
            address = sock.getsockname()[0]
        if not address.startswith(("127.", "169.254.")):
            return [address]
    except OSError:
        pass

    try:
        results = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except socket.gaierror:
        return []
    return sorted({item[4][0] for item in results
                   if not item[4][0].startswith(("127.", "169.254."))})


if __name__ == "__main__":
    for d in (EXAM_DIR, UPLOAD_DIR, MATERIAL_DIR, LIVE_DIR):
        os.makedirs(d, exist_ok=True)
    cleanup_stale_files()
    if os.environ.get("EXAM_NO_BROWSER") != "1":
        threading.Thread(target=open_browser_when_ready, daemon=True).start()
    print("=" * 62)
    print("《计算机文化基础》期末考试工具（正式考试）")
    print("  本机学生入口   http://127.0.0.1:%d" % PORT)
    print("  本机教师后台   http://127.0.0.1:%d/admin" % PORT)
    lan_addresses = get_lan_ipv4_addresses()
    if lan_addresses:
        for address in lan_addresses:
            print("  局域网学生入口 http://%s:%d" % (address, PORT))
            print("  局域网教师后台 http://%s:%d/admin" % (address, PORT))
    else:
        print("  未能自动获取局域网 IPv4 地址，请在命令行运行 ipconfig 查询")
    print("=" * 62)
    app.run(host="0.0.0.0", port=PORT, debug=False, threaded=True)
