import sys


def main(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    # Keep this before importing the GUI/webview stack: the .NET Framework
    # refuses bundled assemblies that still carry a downloaded-file mark.
    if len(arguments) == 2 and arguments[0] == "--unblock-self-test":
        from desktop.startup import save_report, unblock_package
        result = unblock_package()
        save_report(arguments[1], result)
        return 0 if result["attempted"] and not result["failed"] else 1
    from desktop.startup import unblock_package
    unblock_package()
    # Dispatch the elevated helper before importing the GUI/webview stack.
    if "--elevation-helper" in arguments:
        from desktop.helper import main as helper_main
        return helper_main(arguments)
    if len(arguments) == 2 and arguments[0] == "--diagnose":
        from desktop.startup import diagnose, save_report
        result = diagnose()
        save_report(arguments[1], result)
        return 0 if result["passed"] else 1
    if len(arguments) == 2 and arguments[0] == "--smoke-test":
        from desktop.smoke import run
        return run(arguments[1])
    try:
        from desktop.startup import webview2_version
        webview2_version()
        from desktop.window import run
        run()
        return 0
    except Exception as error:
        from desktop.startup import show_startup_error
        show_startup_error(error)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
