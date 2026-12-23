# -*- coding: utf-8 -*-
"""python -X utf8 -m planboard [serve | mcp | changes | handoff | check | onefile]

  serve      화면을 연다(기본, http://127.0.0.1:9410)   --port 9410  --no-open
  mcp        코딩 에이전트용 MCP 서버(stdio)             --caller 이름
  changes    바뀐 것을 글로 본다                         --since 순번·날짜
  handoff    코딩 세션에 넘길 글을 낸다
  check      계획 자료를 검사한다
  onefile    설치 없이 여는 HTML 하나를 만든다           --out 파일

  --practice   진짜 자료 대신 연습용 사본(planboard/data/연습)으로 — 마음껏 눌러 봐도 진짜 계획은 바뀌지 않는다
  --fresh      연습용 사본을 지금의 진짜 자료로 새로 베낀다(--practice 와 함께)
"""
import argparse
import sys


def port_number(text):
    n = int(text)
    if not 1 <= n <= 65535:
        raise argparse.ArgumentTypeError("포트 번호는 1~65535 사이로 준다")
    return n


def main(argv=None):
    p = argparse.ArgumentParser(prog="planboard", description="AX 계획 작업판")
    p.add_argument("--practice", action="store_true", help="연습용 사본으로(진짜 자료는 바뀌지 않는다)")
    p.add_argument("--fresh", action="store_true", help="연습용 사본을 새로 베낀다")
    sub = p.add_subparsers(dest="cmd")
    s = sub.add_parser("serve", help="화면을 연다(기본)")
    s.add_argument("--port", type=port_number, default=None)
    s.add_argument("--no-open", action="store_true", help="브라우저를 열지 않는다")
    m = sub.add_parser("mcp", help="코딩 에이전트용 MCP 서버(stdio)")
    m.add_argument("--caller", default=None, help="활동 기록에 남길 부르는 쪽 이름")
    c = sub.add_parser("changes", help="바뀐 것을 글로")
    c.add_argument("--since", default=None, help="순번(12) 또는 때(2026-12-22)")
    h = sub.add_parser("handoff", help="코딩 세션에 넘길 글")
    k = sub.add_parser("check", help="계획 자료 검사")
    f = sub.add_parser("onefile", help="설치 없이 여는 HTML 하나로")
    f.add_argument("--out", default=None, help="만들 파일(기본: 프로젝트 폴더의 AX_계획작업판.html)")
    for one in (s, m, c, h, k, f):
        one.add_argument("--practice", action="store_true", default=argparse.SUPPRESS, help="연습용 사본으로")
        one.add_argument("--fresh", action="store_true", default=argparse.SUPPRESS, help="연습용 사본을 새로 베낀다")
    a = p.parse_args(argv)
    for stream in (sys.stderr,) if a.cmd == "mcp" else (sys.stdout, sys.stderr):      # MCP 의 표준 출력은 그 서버가 다룬다
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    from . import brief, monitor, paths, suggest
    from . import store as st
    try:
        if a.practice:
            paths.use_practice(a.fresh)
        if a.cmd == "mcp":
            from . import mcp_server
            return mcp_server.main(a.caller)
        if a.cmd in (None, "serve"):
            from . import server
            port = getattr(a, "port", None)
            return server.serve(port or (9411 if a.practice else 9410), not getattr(a, "no_open", False), fixed=bool(port))
        store = st.Store()
        data = store.data()
        if a.cmd == "check":
            if store.problem:
                print("자료를 고쳐야 한다:\n" + store.problem, file=sys.stderr)
                return 1
            print(f"자료 검사 통과: {store.plan}")
            return 0
        if a.cmd == "changes":
            print(brief.digest(store.changes(since=a.since), data))
        elif a.cmd == "onefile":
            from . import onefile
            print(f"만들었다: {onefile.write(store, a.out)}")
        elif a.cmd == "handoff":
            print(brief.handoff(store, suggest.Box(store), monitor.Notes(store)))
        return 0
    except st.Wrong as e:
        print(str(e), file=sys.stderr)
        return 1
    except OSError as e:
        print(f"열지 못했다: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
