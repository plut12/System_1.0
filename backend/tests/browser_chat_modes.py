"""保留旧模式验收命令；当前 Plan 验收使用真实自规划循环。

覆盖 Ask 默认/切回/重生成，以及 Plan 的提问、人工确认、工具、子代理、反思、产物和恢复。
报告位于 artifacts/autonomous-planning/report.json。
"""
import runpy


# 委托新的完整模式验收，不再以单次规划文本冒充规划执行。
def main():
    runpy.run_module('tests.browser_autonomous_tasks', run_name='__main__')


if __name__ == '__main__':
    main()
