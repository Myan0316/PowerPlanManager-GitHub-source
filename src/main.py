import sys
from time import perf_counter


def main(argv=None):
    started = perf_counter()
    arguments = list(sys.argv[1:] if argv is None else argv)
    # The helper flag wins over every other flag, including the self-test.
    # Any combination or ordering must stay out of cleanup and report writing.
    if "--elevation-helper" in arguments:
        from desktop.helper import main as helper_main
        return helper_main(arguments)
    # Keep this before importing the GUI/webview stack: the .NET Framework
    # refuses bundled assemblies that still carry a downloaded-file mark.
    if len(arguments) == 2 and arguments[0] == "--unblock-self-test":
        from desktop.startup import save_report, unblock_package
        result = unblock_package()
        save_report(arguments[1], result)
        return 0 if result["attempted"] and not result["failed"] else 1
    from desktop.startup import unblock_error_text, unblock_package
    unblock_result = unblock_package()
    if unblock_result["failed"]:
        if len(arguments) == 2 and arguments[0] == "--diagnose":
            from desktop.startup import diagnose, save_report
            result = diagnose(unblock_result=unblock_result)
            save_report(arguments[1], result)
            return 0 if result["passed"] else 1
        if len(arguments) == 2 and arguments[0] == "--smoke-test":
            from desktop.startup import save_report
            result = {
                "passed": False,
                "error": unblock_error_text(unblock_result),
                "unblock": unblock_result,
            }
            save_report(arguments[1], result)
            return 1
        from desktop.startup import show_startup_error
        show_startup_error(RuntimeError(unblock_error_text(unblock_result)))
        return 1
    if len(arguments) == 2 and arguments[0] == "--diagnose":
        from desktop.startup import diagnose, save_report
        result = diagnose(unblock_result=unblock_result)
        save_report(arguments[1], result)
        return 0 if result["passed"] else 1
    if len(arguments) == 2 and arguments[0] == "--smoke-test":
        from desktop.smoke import run
        return run(arguments[1])
    # The launcher and extraction precede this Python clock. The UI reports
    # these milestones separately from the WebView navigation timeline.
    timings = {"preflight": round((perf_counter() - started) * 1000, 1)}
    try:
        lease_flag = "--session-writer-lease"
        leased = lease_flag in arguments
        launch_arguments = [argument for argument in arguments if argument != lease_flag]
        if leased and (arguments.count(lease_flag) != 1 or launch_arguments not in ([], ["--login"])):
            raise ValueError("写入租约测试模式只能单独使用或与 --login 一同使用。")
        from desktop.instance import Instance
        with Instance(login=launch_arguments == ["--login"]) as instance:
            if leased and not instance.primary:
                raise RuntimeError("此配置已有运行实例，无法接管它的写入租约。请先退出该实例再重试。")
            if instance.primary:
                from desktop.startup import webview2_version
                webview2_version()
                timings["runtime"] = round((perf_counter() - started) * 1000, 1)
                from desktop.window import run
                # The opt-in must not silently change ordinary launches, login
                # registrations, helper invocations, or the read-only smoke window.
                options = {"require_writer_lease": True} if leased else {}
                run(instance=instance, started=started, timings=timings, **options)
        return 0
    except Exception as error:
        from desktop.startup import show_startup_error
        show_startup_error(error)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
