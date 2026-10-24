"""不提供 HTTP 接口的可停止常驻任务示例。"""

from threading import Thread


class Plugin:
    """适用于持续监听任务；周期性工作优先使用共享调度器。"""

    def __init__(self, context):
        self.context = context
        self.thread = None

    def start(self):
        """由宿主统一启动线程，模块导入阶段保持无副作用。"""
        self.thread = Thread(target=self._run, name=f"plugin-{self.context.id}")
        self.thread.start()

    def _run(self):
        try:
            while not self.context.stop_event.wait(60):
                self.context.logger.info("后台任务运行中")
        except Exception:
            self.context.logger.exception("后台任务异常退出")

    def stop(self):
        """停止信号由宿主提前设置，释放资源前等待线程结束。"""
        if self.thread is not None:
            self.thread.join()


def create_plugin(context):
    """创建可由宿主管理生命周期的任务实例。"""
    return Plugin(context)
