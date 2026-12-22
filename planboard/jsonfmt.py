# -*- coding: utf-8 -*-
"""사람이 고치기 쉬운 JSON 꼴. 준비_자료.json 을 처음 쓴 꼴과 같다:
묶음은 줄을 나누고, 낱값 목록과 짧은 묶음(150자까지)은 한 줄로 쓴다."""
import json

WIDTH = 150


def _q(x):
    return json.dumps(x, ensure_ascii=False)


def _dump(obj, level):
    pad = "  " * level
    if isinstance(obj, dict):
        if not obj:
            return "{}"
        if all(not isinstance(v, (dict, list)) for v in obj.values()):
            one = "{" + ", ".join(f"{_q(k)}: {_q(v)}" for k, v in obj.items()) + "}"
            if len(one) <= WIDTH:
                return one
        return "{\n" + ",\n".join(f"{pad}  {_q(k)}: {_dump(v, level + 1)}" for k, v in obj.items()) + f"\n{pad}" + "}"
    if isinstance(obj, list):
        if all(not isinstance(v, (dict, list)) for v in obj):
            return "[" + ", ".join(_q(v) for v in obj) + "]"
        return "[\n" + ",\n".join(f"{pad}  {_dump(v, level + 1)}" for v in obj) + f"\n{pad}]"
    return _q(obj)


def dumps(obj):
    return _dump(obj, 0) + "\n"
