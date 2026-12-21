import sys


def selftest(url: str, out_dir: str, report: str):
    """Headless check used by build.ps1: VideoDownloader.exe --selftest URL OUTDIR REPORT.json"""
    import json
    from vdl import engine, update
    result = {"engine": update.current(), "ffmpeg": engine.find_ffmpeg(), "js": list(engine.available_js_runtimes())}
    try:
        info = engine.analyze(url)
        result["title"] = info.title
        events = []
        engine.Downloader(info.url, "best", out_dir, lambda p: events.append((p.status, p.text, p.filepath))).run()
        result["final"] = events[-1]
    except Exception as exc:  # noqa: BLE001
        result["error"] = repr(exc)
    with open(report, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)


if __name__ == "__main__":
    from vdl import update
    if len(sys.argv) == 4 and sys.argv[1] == "--engine-check":
        update.engine_check(*sys.argv[2:])
        sys.exit()
    if "--quit" not in sys.argv:
        update.activate()       # must come before anything imports yt-dlp
    if len(sys.argv) == 5 and sys.argv[1] == "--selftest":
        selftest(*sys.argv[2:])
    else:
        from vdl.gui import main
        main()
