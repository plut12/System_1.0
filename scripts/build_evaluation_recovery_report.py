"""读取已保存的评测证据，生成展示失败用例重跑结果的恢复报告。"""
import html
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = ROOT / 'artifacts'


# 将已保存的恢复评测证据整理为报告，便于对照原失败案例及重跑结果。
def main():
    old = json.loads((ARTIFACTS / 'evaluation-failure-dc650260.json').read_text(encoding='utf-8'))
    new = json.loads((ARTIFACTS / 'evaluation-recovery-live-report.json').read_text(encoding='utf-8'))
    supplement_path = ARTIFACTS / 'evaluation-recovery-supplement-report.json'
    supplement = json.loads(supplement_path.read_text(encoding='utf-8')) if supplement_path.exists() else None
    supplemental_trials = {t['case_id']: t for t in supplement['trials']} if supplement else {}
    originals = {t['case_id']: t for t in old['trials']}
    metrics = new['metrics']
    rows, details = [], []
    for trial in new['trials']:
        events, usage = trial['events'], trial['usage']
        required = [g for g in trial['grades'] if g['required']]
        check = f"{sum(g['passed'] for g in required)}/{len(required)}" if required else '未执行'
        state = '已执行，待质量复核' if trial['status'] == 'completed' and all(g['passed'] for g in required) else trial['status']
        measured = f"{usage.get('measured_calls', 0)}/{usage.get('calls', 0)}"
        denied = sum(e['type'] == 'tool_denied' for e in events)
        retries = sum(e['type'] == 'model_diagnostic' and e['data'].get('phase') in {'repair_started', 'output_retry_started'} for e in events)
        extra = supplemental_trials.get(trial['case_id'])
        extra_checks = [g for g in extra['grades'] if g['required']] if extra else []
        extra_passed = bool(extra and extra['status'] == 'completed' and extra_checks and all(g['passed'] for g in extra_checks))
        extra_state = '补测已执行、自动检查通过，待质量复核' if extra_passed else extra['status'] if extra else '—'
        rows.append([trial['case_id'], originals[trial['case_id']]['error_code'], state, trial['error_code'] or '—',
                     check, measured, str(denied), str(retries), extra_state])
        details.append(f"<details><summary>{html.escape(trial['case_id'])} · {html.escape(state)}</summary>"
                       f"<pre>{html.escape(trial['output'] or '暂无完整交付正文')}</pre></details>")
        if extra:
            details.append(f"<details><summary>{html.escape(trial['case_id'])} · 独立补测</summary>"
                           f"<pre>{html.escape(extra['output'] or '暂无完整交付正文')}</pre></details>")
    header = ['用例', '原错误', '复测状态', '当前错误', '必要检查', '实测/调用', '越权执行', '纠正/精简重生成', '独立补测']
    md = ['# 评测故障修复与真实模型复测', '',
          f"原批次：`{old['run']['id']}`；复测：`{new['id']}`。", '',
          f"模型：DeepSeek-V4-Flash；当前批次状态：{new['status']}；结论：{new['verdict']}。", '',
          f"{metrics['finished']}/{metrics['planned']}项执行结束，{metrics['auto_passed']}项自动检查通过，"
          f"{metrics['calls']}次模型调用，{metrics['measured_calls']}次有实测Token，计入预算{metrics['charged_tokens']:,} Token。", '',
          '真实题库、模型配置和原专家指令/Skill保持一致，在隔离组织验证。历史用户批次未覆盖；执行成功及自动检查不等于专业审稿通过，仍待人工复核。', '',
          '| ' + ' | '.join(header) + ' |', '| ' + ' | '.join(['---'] * len(header)) + ' |']
    md += ['| ' + ' | '.join(row) + ' |' for row in rows]
    extra_note = ''
    if supplement:
        sm = supplement['metrics']
        extra_note = (f"单独补测批次 {supplement['id']}：{supplement['status']}，"
                      f"{sm['auto_passed']}/{sm['planned']}项自动检查通过，{sm['calls']}次调用，"
                      f"{sm['measured_calls']}次实测用量。主批次的基础设施失败保留，不合并计算主批次通过率。")
        md += ['', extra_note]
    md += ['', '已修复隐藏180秒上限、动作参数/工具名校验、来源元数据误伤运行指纹、API流用量统计；'
           '为明确截断增加一次受原预算约束的精简重生成。保留真实执行代码指纹与权限隔离。', '',
           '验证：143项后端回归、前端类型检查/构建、8项浏览器检查和Ruff通过。', '',
           '原始报告：`evaluation-recovery-live-report.json`；根因与过程：`../docs/evaluation-failure-notes.md`。']
    text = '\n'.join(md) + '\n'
    (ARTIFACTS / 'evaluation-recovery-summary.md').write_text(text, encoding='utf-8')
    table = '<table><thead><tr>' + ''.join(f'<th>{html.escape(v)}</th>' for v in header) + '</tr></thead><tbody>'
    table += ''.join('<tr>' + ''.join(f'<td>{html.escape(v)}</td>' for v in row) + '</tr>' for row in rows) + '</tbody></table>'
    page = '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
    page += '<title>评测故障修复与复测报告</title><style>body{font:16px/1.7 system-ui;max-width:1260px;margin:40px auto;padding:0 24px;color:#172635;background:#f8fafc}h1{font-size:28px}table{border-collapse:collapse;display:block;overflow:auto;background:white}th,td{border:1px solid #dbe2e8;padding:10px;text-align:left;white-space:nowrap}details{padding:14px;margin:16px 0;background:white;border:1px solid #dbe2e8;border-radius:8px}summary{cursor:pointer;font-weight:600}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:15px/1.8 system-ui}</style>'
    page += '<h1>评测故障修复与真实模型复测</h1>'
    page += ''.join(f'<p>{html.escape(line)}</p>' for line in md[2:9] if line)
    page += '<p>复测使用原六题、原模型和原专家包，在隔离组织运行；自动检查通过后仍须人工复核审稿质量。历史结果未覆盖。</p>'
    page += table + '<h2>实际交付正文</h2>' + ''.join(details)
    if extra_note:
        page += '<p>' + html.escape(extra_note) + '</p>'
    page += '<p>修复包括超时配置、严格动作校验、来源元数据与执行指纹分离、API用量统计和一次有界截断恢复。143项后端回归、前端构建、8项浏览器检查和Ruff通过。</p></html>'
    (ARTIFACTS / 'evaluation-recovery-report.html').write_text(page, encoding='utf-8')
    print(new['status'], metrics['finished'], '/', metrics['planned'], 'auto_passed', metrics['auto_passed'])


if __name__ == '__main__':
    main()
