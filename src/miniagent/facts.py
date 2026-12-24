"""Conservative, deterministic extraction shared by offline replay and compression."""

import re


def update_facts(facts, text, seq):
    for part in re.split(r"[，,。；;！!\n]", text):
        part = part.strip()
        if re.search(r"什么|谁|[?？]|[吗呢么]$|不要叫我|别叫我", part):
            continue
        if match := re.fullmatch(
            r"(?:以后|现在|请|你可以|以后请)?(?:我叫|我改叫|改叫|叫我)([\w·]{1,12})",
            part,
        ):
            facts["姓名"] = [match[1], seq]
        for key, pattern in {
            "职业": r"我是(?:一名)?(.{1,32}(?:工程师|开发者|设计师|老师|学生))",
            "语言偏好": r"(?:以后)?(?:代码)?(?:优先|请优先|默认)(?:使用|用)(.{1,30})",
            "避免": r"(?:我不喜欢|不要|避免)(?:使用)?(.{1,32})",
            "回答风格": r"(?:以后)?回答(?:尽量|请|要)?(.{1,16})",
        }.items():
            if match := re.fullmatch(pattern, part):
                facts[key] = [match[1].strip(), seq]
        if match := re.fullmatch(r"我不叫([\w·]{1,12})", part):
            if facts.get("姓名", [None])[0] == match[1]:
                facts.pop("姓名", None)
