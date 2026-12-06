# -*- coding: utf-8 -*-
"""题库完整性校验脚本（理论题 + 操作题）

用法:
    python scripts/check_bank.py                 # 校验 data/questions 与 data/operations 下全部题库
    python scripts/check_bank.py <文件路径> ...   # 只校验指定文件
"""
import json
import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
QUESTION_DIR = os.path.join(BASE_DIR, "data", "questions")
OPERATION_DIR = os.path.join(BASE_DIR, "data", "operations")
LETTERS = "ABCDEF"


def check_theory(data):
    errors = []
    questions = data.get("questions", [])
    ids, counts = set(), {}
    for q in questions:
        qid = str(q.get("id", ""))
        if not qid:
            errors.append("题目缺少 id")
        elif qid in ids:
            errors.append("id 重复: " + qid)
        ids.add(qid)
        t = q.get("type")
        counts[t] = counts.get(t, 0) + 1
        if not (q.get("stem") or "").strip():
            errors.append((qid or "?") + " 题干为空")
        if not (q.get("explanation") or "").strip():
            errors.append((qid or "?") + " 缺少解析")
        if q.get("difficulty") not in (1, 2, 3):
            errors.append((qid or "?") + " 难度不合法")
        opts = q.get("options") or []
        if t == "single":
            if len(opts) != 4 or any(not str(o).strip() for o in opts):
                errors.append((qid or "?") + " 单选选项须为 4 个非空")
            if q.get("answer") not in LETTERS[:4]:
                errors.append((qid or "?") + " 单选答案须为 A~D")
        elif t == "multiple":
            if not (4 <= len(opts) <= 6) or any(not str(o).strip() for o in opts):
                errors.append((qid or "?") + " 多选选项须为 4~6 个非空")
            ans = q.get("answer")
            if (not isinstance(ans, list) or not (2 <= len(ans) <= len(opts))
                    or any(a not in LETTERS[:len(opts)] for a in ans)):
                errors.append((qid or "?") + " 多选答案须为 2 个以上合法选项字母")
        elif t == "judge":
            if opts != ["正确", "错误"]:
                errors.append((qid or "?") + " 判断题选项须为 [正确,错误]")
            if q.get("answer") not in ("正确", "错误"):
                errors.append((qid or "?") + " 判断题答案须为 正确/错误")
        elif t == "fill":
            ans = q.get("answer")
            ok = (isinstance(ans, str) and ans.strip()) or (
                isinstance(ans, list) and bool(ans) and all(str(a).strip() for a in ans))
            if not ok:
                errors.append((qid or "?") + " 填空题答案不合法")
        else:
            errors.append((qid or "?") + " 题型不合法: " + str(t))
    stems = [q.get("stem", "") for q in questions]
    dup = len(stems) - len(set(stems))
    if dup:
        errors.append("重复题干 %d 条" % dup)
    return "题型 %s 共 %d 题" % (counts, sum(counts.values())), errors


def check_operations(data):
    errors = []
    ops = data.get("operations", [])
    ids = set()
    for op in ops:
        oid = str(op.get("id", ""))
        if not oid:
            errors.append("操作题缺少 id")
        elif oid in ids:
            errors.append("id 重复: " + oid)
        ids.add(oid)
        if not (op.get("title") or "").strip():
            errors.append((oid or "?") + " 缺少标题")
        if not (op.get("task") or "").strip():
            errors.append((oid or "?") + " 缺少任务要求")
        reqs = op.get("requirements") or []
        if not isinstance(reqs, list) or not reqs or any(not str(r).strip() for r in reqs):
            errors.append((oid or "?") + " 评分要点须为非空数组")
        if op.get("submit_type") not in ("file", "screenshot"):
            errors.append((oid or "?") + " submit_type 不合法")
        mp = op.get("max_points")
        if not isinstance(mp, (int, float)) or not (1 <= mp <= 30):
            errors.append((oid or "?") + " max_points 不合法（须为 1~30）")
    titles = [op.get("title", "") for op in ops]
    dup = len(titles) - len(set(titles))
    if dup:
        errors.append("重复标题 %d 条" % dup)
    return "操作题共 %d 题" % len(ops), errors


def main():
    # Windows 控制台默认使用 GBK 编码，无法输出 ✓/✗ 字符会导致脚本崩溃，
    # 统一将标准输出转换为 UTF-8，保证校验结果可正常显示。
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except (OSError, ValueError):
            pass
    files = sys.argv[1:]
    if not files:
        files = [os.path.join(QUESTION_DIR, f) for f in sorted(os.listdir(QUESTION_DIR)) if f.endswith(".json")]
        if os.path.isdir(OPERATION_DIR):
            files += [os.path.join(OPERATION_DIR, f) for f in sorted(os.listdir(OPERATION_DIR)) if f.endswith(".json")]
    total_errors = 0
    for path in files:
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as e:
            print("== %s ==  无法读取: %s" % (path, e))
            total_errors += 1
            continue
        if "operations" in data:
            summary, errors = check_operations(data)
        else:
            summary, errors = check_theory(data)
        print("== %s (%s) ==  %s" % (os.path.basename(path), data.get("name", ""), summary))
        for e in errors:
            print("  ✗ " + e)
            total_errors += 1
        if not errors:
            print("  ✓ 全部通过")
    print("\n问题共 %d 处" % total_errors)
    sys.exit(1 if total_errors else 0)


if __name__ == "__main__":
    main()
