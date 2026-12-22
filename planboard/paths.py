# -*- coding: utf-8 -*-
"""파일이 있는 곳. 시험과 다른 PC에서는 환경 변수로 바꾼다.

    PLANBOARD_PLAN   계획 자료 파일(기본: _plan/tracks3/prep/준비_자료.json)
    PLANBOARD_DATA   작업판이 쓰는 폴더(변경 기록·제안·아카이브·녹음. 기본: planboard/data)
"""
import os
import pathlib
import shutil

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
WEB = HERE / "web"
PREP = ROOT / "_plan" / "tracks3" / "prep"            # 준비 현황판 생성기가 있는 곳
PRACTICE = HERE / "data" / "연습"                     # 연습용 사본이 놓이는 곳


def plan_path():
    return pathlib.Path(os.environ.get("PLANBOARD_PLAN") or PREP / "준비_자료.json")


def data_dir():
    return pathlib.Path(os.environ.get("PLANBOARD_DATA") or HERE / "data")


def practice():
    """연습용 사본을 쓰고 있나"""
    return os.environ.get("PLANBOARD_PRACTICE") == "1"


def use_practice(fresh=False):
    """진짜 자료를 베낀 연습용 사본을 쓰게 한다(없을 때만 베낀다. fresh 면 새로 베낀다). 진짜 자료는 바뀌지 않는다."""
    if fresh and PRACTICE.exists():
        shutil.rmtree(PRACTICE)
    PRACTICE.mkdir(parents=True, exist_ok=True)
    plan = PRACTICE / "준비_자료.json"
    if not plan.exists():
        shutil.copyfile(PREP / "준비_자료.json", plan)
    os.environ.update({"PLANBOARD_PLAN": str(plan), "PLANBOARD_DATA": str(PRACTICE / "data"), "PLANBOARD_PRACTICE": "1"})
    return plan
