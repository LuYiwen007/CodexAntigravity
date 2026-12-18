"""Resolve the current user turn before any model is called."""

import re

LABEL = {"codex": "Codex", "agy": "Antigravity"}
SOLO = {"codex": "CODEX_SOLO", "agy": "AG_SOLO"}
AGENT = r"(?<![a-z0-9_])(?:antigravity|anti[- ]gravity|agy|ag|codex)(?![a-z0-9_])"
QUALIFIER = r"(?:只(?:能|需要|需|要|允许|想|想要)?|仅(?:限|需|需要|允许)?|单独|独自|唯独|专门|单用|单让|单由|单靠)"
VERB = r"(?:(?:使用|用|启用|叫|让|由|交给|委托|请|调用|指定|选择|允许|安排|派|给|通过|给到|要求|让给|找|限于|限|要|请用|希望|希望由|单独|一个|交由|指派|保留|启动|派给|这次|本次|这个任务)\s*){0,5}"
NEG = r"(?:不(?:要|用|允许|得|可以|能|需要|必|再|准|需要再)?|禁止|别|无需|避免|拒绝|排除)"
DIRECT = re.compile(
    rf"(?:{QUALIFIER}\s*{VERB}|(?:only|solely|exclusively)\s+(?:(?:use|call|ask|let|with|by|run)\s+)?|^/|^@)"
    rf"(?P<before>{AGENT})|(?P<after>{AGENT})\s*(?:来)?(?:单独|自己|独自|独立(?:完成|负责|处理|操作|执行|进行|工作|来)|一个(?:人|模型|agent)?(?:来|做|处理|操作|执行|就|负责|完成|进行|工作|即可)|即可|就行|就好|alone\b|only\b|exclusively\b)",
    re.I | re.M,
)
EXCLUDE = re.compile(
    rf"(?:{NEG}\s*{VERB}|(?:do not|don['’]t|never|without|no)\s+(?:(?:use|using|involve|call|ask|run)\s+)?)"
    rf"(?P<before>{AGENT})|(?P<after>{AGENT})\s*(?:不要|别|不(?:用|许|要|必|得|需|允许)?|无需)(?:参与|加入|介入|操作|执行|调用|工作|运行|出手|干预)",
    re.I,
)


def resolve(prompt, fallback="auto"):
    if fallback not in ("auto", *SOLO):
        raise ValueError("未知的执行方式")
    text = re.sub(r"\x60\x60\x60.*?\x60\x60\x60", "", prompt, flags=re.S)

    text = re.sub(r"(?<=\S)[@＠](?=\w)", "", text)
    text = re.sub(r"(?<!^)\s+[@＠](?=[a-z])", " ", text, flags=re.I)
    text = re.sub(r"[\x60*“”\u300a\u300b]", "", text)

    def names(pattern):
        return {
            "codex" if (m["before"] or m["after"]).lower() == "codex" else "agy"
            for m in pattern.finditer(text)
        }

    chosen, excluded = names(DIRECT), names(EXCLUDE)
    if len(chosen) > 1 or len(excluded) > 1 or chosen & excluded:
        raise ValueError("单独执行指令有冲突，请明确选择一个 Agent。尚未发送任务。")
    if chosen:
        return chosen.pop()
    if excluded:
        return (set(SOLO) - excluded).pop()
    if re.search(
        r"(?:不要|禁止|不用|无需|取消|不(?:允许|要再))\s*(?:双端|双人|双方|两边|两个|agent|自动|进行|再|来回|多轮|\s)*(?:协作|轮回|对话循环|轮流|互相调用|循环|交替)",
        text,
        re.I,
    ):
        found = {
            ("codex" if a.lower() == "codex" else "agy") for a in re.findall(AGENT, text, re.I)
        }
        if len(found) == 1:
            return found.pop()
        if fallback == "auto":
            raise ValueError("已禁用协作，请先选择仅 Codex 或仅 Antigravity。")
    # Ambiguous exclusive instructions must never silently start the review loop.
    if fallback == "auto" and re.search(
        r"(?:只让|只用|只由|仅让|仅限|仅由|单独让|只允许|only use|exclusively use)[^。!?，,\n]{0,30}"
        + AGENT,
        text,
        re.I,
    ):
        raise ValueError("检测到单独执行要求。请在输入栏选择仅 Codex 或仅 Antigravity。")
    return fallback
