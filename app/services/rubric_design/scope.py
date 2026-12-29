"""Prepare frozen audio exclusions for public and hidden rubric prompts."""


def scope_fields(scope):
    return {} if scope is None else {'evaluation_scope': scope.model_dump(mode='json')}


def current_scope_coverage_template(scope, checkpoint):
    """Planning data only: never insert these rows into a model's returned draft."""
    current = [e for e in scope.exclusions if e.checkpoint == checkpoint]
    retained = list(dict.fromkeys(quote for e in current for quote in e.retained_quotes))
    return {'checkpoint': checkpoint,
        'out_of_scope': [{'checkpoint': checkpoint, 'source_quote': e.source_quote,
            'property': 'Excluded audio', 'rubric_ids': [], 'disposition': 'out_of_scope',
            'reason': e.reason} for e in current],
        'retained': [{'checkpoint': checkpoint, 'source_quote': quote,
            'property': 'Retained non-audio requirement', 'rubric_ids': [], 'disposition': 'covered',
            'reason': 'Preserve the non-audio requirement.'} for quote in retained],
        'policy': 'Author must fill retained rubric_ids with actual non-audio parent IDs. '
            'This is only the current scope portion of coverage, not the complete prompt coverage. '
            'Do not copy historical exclusions or retained_quotes into current coverage. Preserve full '
            'evaluation_scope and historical non-audio obligations through parent prompt_refs / atom '
            'source_refs and current-prompt preservation coverage. No draft is automatically repaired.'}


SCOPE_GUIDANCE = """
可选evaluation_scope是调用方冻结的本次评分范围，不是模型可修订的建议。
exclude_audio=true时任何父项或原子（含hidden）不得要求声音/音乐/音色/音量/同步音频或音频取证；
即使历史题面有声音也不生成音频评分义务，不把它记成capability_gap、unresolved或UNKNOWN。
exclusions仅排除逐字列出的纯音频片段，不得扩大为整句、整父项或删除相邻的非音频要求。
public生成时当前轮每个排除片段必须恰好一条coverage disposition=out_of_scope、rubric_ids=[]，
source_quote和reason照抄冻结清单。只有当前轮排除项的retained_quotes才逐条以原文coverage covered绑定非音频父项。
coverage所有条目仅允许当前checkpoint及当前task_prompt原文；历史排除和历史retained_quotes不得复制进当前coverage。
完整evaluation_scope仍保留历史排除；历史非音频义务仍须通过父项prompt_refs、原子source_refs保留，
并用当前题面的保留/回归条款建立coverage，不删除历史要求，也不伪造当前引文。
current_scope_coverage_template是程序派生的当前范围条目模板，不是完整coverage，也不是已通过的草稿；
作者须为retained条目填写实际非音频父项ID，并补齐当前题面其他coverage。
混合旧父项使用revise并保留非音频部分；纯音频旧父项才可out_of_scope，并用SCOPE_EXCLUSION
finding引用完整旧父项及冻结排除原文。父项/原子引用缩到实际非音频片段，不把排除片段放入被测要求。
SCOPE_EXCLUSION.prompt_refs仅放精确冻结排除引用；retained非音频引用另用普通父项/原子来源引用或非scope审计finding，
不能混入SCOPE_EXCLUSION.prompt_refs，也不能自行扩大排除清单。
范围只改变声音义务，不授权删除音频触发事件、视觉反馈、时间规则或其他非音频行为。
可选revision_reason是调用方要求核查的修订方向，须结合旧稿和真实来源处理；它本身不是新增或放宽题面要求的依据。
"""
