"""Resolve the latest direct instruction before constructing any model context."""
import re
import unicodedata

SOLO = {"codex":"CODEX_SOLO", "agy":"AG_SOLO"}
NAMES = {"codex":"Codex", "agy":"Antigravity"}
_AGENT = r"@?(codex|anti[\s_-]*gravity|agy|ag)(?![a-z0-9_])"
_ONLY = r"(?:只(?:能|需|要|许|允许|需要|可以)?|仅(?:限|需|允许|用|由|有|可)?|单独|独自|唯独|就)"
_VERB = r"(?:请|给|交给|由|用|使用|让|要|叫|调用|启用|安排|派|指派|允许|选择|指定|通过|使|交由|需要|派给|依靠|保留|运行|开|开启|找|麻烦|希望|想|准|希望由|可以|一个|单独|这次|本次|给我|限于|你|采用|动用|agent|:)"
_PATTERNS = (
    _ONLY + r"\s*(?:" + _VERB + r"\s*){0,6}" + _AGENT,
    _AGENT + r"\s*(?:一个(?:人|代理|agent)?|自己|单独|独自|独立|独享|单人|单方|独立完成|alone\b|only\b|exclusively\b)",
    r"\b(?:only|just|solely|exclusively)\s+(?:(?:let|use|run|call|ask|with|by|using|have)\s+){0,3}" + _AGENT,
    r"^\s*(?:请\s*)?(?=@)" + _AGENT,
)
_DENY = (
    r"(?:不要|不用|别|禁止|不准|不允许|无需|不能|不需要|不让|不使用|排除|关闭|跳过|禁用|不必|不调用|不启用)"
    r"\s*(?:(?:再|让|用|使用|调用|启用|安排|交给|经过|通过|去|找|由|给|请|麻烦|有)\s*){0,6}" + _AGENT,
    _AGENT + r"\s*(?:不要|不许|不得|无需|不准|别|不)(?:再)?(?:参与|介入|执行|调用|加入|操作|工作|审查|规划|修改|动手)",
    r"(?:without|do not use|don't use|no|skip|exclude)\s+" + _AGENT,
)


def resolve(text, mode="auto"):
    if mode not in {"auto", *SOLO}:
        raise ValueError("请选择协作或单个 Agent")
    text = unicodedata.normalize("NFKC", text).casefold()
    text = re.sub(r"\x60{3}[\s\S]*?\x60{3}|^>.*$", " ", text, flags=re.M)
    text = re.sub(r"[\x60*【】「」‘’“”]", "", text)
    matches = set()
    for negative, rules in ((False, _PATTERNS), (True, _DENY)):
        for rule in rules:
            for m in re.finditer(rule, text):
                if not negative and text[:m.start()].endswith(("不","不是","并非","不要","禁止","别")):
                    continue
                agent = "codex" if m[1] == "codex" else "agy"
                matches.add(("agy" if agent == "codex" else "codex") if negative else agent)
    if len(matches) > 1:
        raise ValueError("指令包含冲突的 Agent 限制。请明确只用 Codex、只用 Antigravity 或使用双端协作。")
    if matches:
        return matches.pop()
    if re.search(r"(?:恢复|改为|开启|切换到|使用)(?:双端|双方|双人|两个agent|双agent|自动|轮回)协作",text):
        return "auto"
    if mode == "auto" and re.search(
            r"(?:不要|禁止|不需要|不用|取消|停止|不允许)(?:再|进行|开启|使用|任何){0,3}"
            r"(?:轮回|轮流|双端协作|协作|循环对话)|单(?:个)?\s*agent|单端(?:模式|执行)|仅一方", text):
        agents = {"codex" if m[1]=="codex" else "agy" for m in re.finditer(_AGENT,text)}
        if len(agents) == 1:
            return agents.pop()
        raise ValueError("已停用协作。请指定仅 Codex 或仅 Antigravity。")
    return mode
