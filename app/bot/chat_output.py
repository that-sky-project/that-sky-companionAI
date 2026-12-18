"""T173：先合并整轮正文，再分句；网页链接仍由原聊天审核规则处理。"""
import html
import re
import unicodedata


# 不把模型的文本协议升级成工具权限。只剥离完整的区块；残片、裸参数等宁可整段不发。
_BLOCK = re.compile(
    r"<\s*(?P<tag>think(?:ing)?|reasoning|analysis|tool[_-]?(?:calls?|use|result)|"
    r"function[_-]?calls?|invoke|parameter|[|｜]dsml[|｜][a-z_]+)\b[^>]*>"
    r".*?</\s*(?P=tag)\s*>|\x60{3}.*?\x60{3}|~~~.*?~~~", re.I | re.S)
_ACTION = re.compile(r"[\[【]\s*(?:动作|站姿)\s*[:：]\s*[^\]】\s]+\s*[\]】]")
_URL = re.compile(r"(?:https?://|www\.)[^\s，。！？；<>{}\u3400-\u9fff]+", re.I)
_CONTROL = re.compile(
    r"<\s*/?\s*(?:[|｜]|tool|think|analysis|reasoning|function|invoke|parameter|arg\b|"
    r"action|assistant|system|response|result|call|dsml|动作|站姿|思考|工具)|[|｜]dsml|"
    r"[\[【「〔(<]\s*/?\s*(?:动作|动\s*作|站\s*姿|工具|思考|action|function|tool|think)|"
    r"(?:动\s*作|站\s*姿|调用工具|函数调用|工具调用|思考过程|内部(?:原因|说明)|"
    r"失败原因|错误(?:信息|码)|识别(?:结果|信息|失败原因)|工具(?:结果|参数)|系统提示|内部错误)\s*[:=]|"
    r"\x60\s*[a-z0-9_]|\x60{2}|\{\s*[a-z_\"'\[{]|[\"'\]}]\s*\}|~~~|\[\s*(?:[\"'\[\]]|[-\d.]+\s*[,\]]|(?:true|false|null)\b)|"
    r"[\"'][a-z][\w.-]*[\"']\s*:|(?:^|[^a-z])(?:reason|detail|args|arguments|scope|"
    r"categories|parameters|tool|action|function|error(?:\s*code)?|traceback|reasoning|analysis|"
    r"thinking|field_id|seat_id|msg_id|finish_reason)\s*[:=(]|"
    r"char\s*sky\s*kid|(?:tool|function)\s*(?:[_-]|calls?\b)|"
    r"(?<![a-z0-9])[a-z][a-z0-9]*_(?:[a-z0-9_]{2,})|(?<![a-z0-9])[a-z][a-z0-9]{2,}_[a-z0-9_]+|"
    r"(?<![a-z0-9])(?:err(?:or)?[-: ]?\d+|[a-z]+(?:error|exception)|(?-i:TIMEOUT|FAILED)|"
    r"traceback|unauthorized|forbidden|permission denied|bad request|invalid request)(?![a-z0-9])|"
    r"(?<![a-z0-9])[a-z][a-z0-9.]*\((?:[\"'\d]|[a-z]+\s*=|\))|"
    r"(?<![a-z])(?:sit|stand|move|emote|send|respond|invoke|call|list|check|get|change|use|search|open|set)"
    r"[a-z0-9]*\(|"
    r"(?:装扮|斗篷|发型|面具|衣服|背饰|鞋子|面饰|发饰|尾饰|裤子|颈部)\s*[:#]?\s*#\d+|"
    r"^#\s*\d+$|#\d{6,}|名称未知\s*\(ID|染色码\s*\d|互动邀请代码\s*\d|座位号\s*\d", re.I)


def _join(value):
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        if value.get("type") not in (None, "text", "output_text", "text_delta"):
            return ""
        return _join(value.get("text") or value.get("content") or value.get("delta"))
    if isinstance(value, (list, tuple)) or hasattr(value, "__next__"):
        return "\n".join(filter(None, map(_join, value)))
    return ""


def visible_text(value, *, actions=False):
    """仅正文。actions 暂留现有动作标签供原权限/意图流程消费，绝不在聊天出口保留。"""
    text = _join(value)
    if not text or len(text) > 32768:
        return ""
    text = _BLOCK.sub("", text)
    check = _ACTION.sub("", text)
    probe = unicodedata.normalize("NFKC", _URL.sub(" ", html.unescape(check)))
    probe = re.sub(r"[\u200b-\u200f\u2060\ufeff]", "", probe)
    # 兼容层常用换行拼接多个 content 块，甚至会在标记/错误码中间断开。
    if _CONTROL.search(probe) or _CONTROL.search(re.sub(r"[ \t]*[\r\n]+[ \t]*", "", probe)):
        return ""
    return (text if actions else check).strip()


def outfit_name(value):
    """名称表中确有中文的条目，不把内部 key、编号或拆开的英文当作衣名。"""
    if (isinstance(value, str) and re.search(r"[\u3400-\u9fff]", value)
            and not re.search(r"[#＃]\s*\d|[\r\n]", value) and visible_text(value) == value):
        return value
    return None
