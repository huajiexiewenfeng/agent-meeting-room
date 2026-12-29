"""Resolve only deliberate, unambiguous spoken addresses. Never guess a recipient."""
import re
import unicodedata

_NUMBERED=re.compile(r'([0-9零〇一二两三四五六七八九十百]+)号助手')

_NON_SPEECH=re.compile(
    r'[嗯呃唔啊额咳哼]+|咳嗽声?|清嗓(?:子|声)?|噪音|背景音|杂音|静音|无语音|'
    r'cough(?:ing|s)?|throatclearing|noise|silence|music|sneeze')

# ASR may concatenate Chinese and English, insert spaces, or omit punctuation.
# Retain offsets so the question itself (case, numbers and punctuation) stays intact.
def _compact(raw):
    letters, ends = [], []
    for index, char in enumerate(raw):
        for ch in unicodedata.normalize('NFKC',char).casefold():
            if ch.isalnum():
                letters.append(ch)
                ends.append(index+1)
    return ''.join(letters),ends


def _aliases(name):
    name = _compact(name)[0]
    if len(name)<2 or name in {'ai','所有人','全体','大家','所有成员','助手','经理','机器人','manager'}:
        return
    if not _NUMBERED.fullmatch(name):
        yield name
        if name.endswith('manager'):
            yield name[:-7]+'经理'


def _number(raw):
    if raw.isascii() and raw.isdigit():
        return int(raw)
    digits='零一二三四五六七八九'
    raw=raw.replace('两','二').replace('〇','零')
    if not re.fullmatch(r'[零一二三四五六七八九十百]+',raw):
        return None
    if not ('十' in raw or '百' in raw):
        return int(''.join(str(digits.index(ch)) for ch in raw))
    parts=re.fullmatch(r'(?:([一二三四五六七八九])百零?)?(?:([一二三四五六七八九]?)十)?([一二三四五六七八九])?',raw)
    if not parts:
        return None
    h,t,u=parts.groups()
    return 100*digits.index(h or '零')+10*(0 if t is None else digits.index(t or '一'))+digits.index(u or '零')


def _cites_speaker(words,end,mentions,agents):
    """One quoted source in an explicit follow-up, never another addressee."""
    if len(mentions)!=1:
        return False
    start,stop,mid=mentions[0]
    if start<=end or not any(a['id']==mid for a in agents):
        return False
    if not re.fullmatch(r'(?:请你?|麻烦你?|能否|能不能)?(?:根据|结合|参考|按照|针对|刚才|刚刚)',words[end:start]):
        return False
    if not re.match(r'(?:的(?:回答|答复|建议|分析|发言|方案|意见|结论|观点|说明)|'
                    r'(?:刚才|刚刚|之前)?(?:说|提到|给出|提出|回答|介绍|讲)的)',words[stop:]):
        return False
    return (words[start:stop] not in words[stop:] and
            not re.search(r'你们|两位|两人|分别回答|一起回答|都回答',words[stop:]))


def address(raw,agents,focus=0,*,sharing=False):
    """Return a room seat id and the question, or a local-only reason to skip."""
    spoken,ends=_compact(raw)
    if '@' in unicodedata.normalize('NFKC',raw):
        return 'ambiguous',None
    offset=re.match(r'^(?:你好)?(?:请问|麻烦问一下)?',spoken).end()
    matches=[]
    reserved=[]
    for seat in agents:
        # A display name like "四号助手" could identify somebody other than seat 4.
        numbered=_NUMBERED.fullmatch(_compact(seat['name'])[0])
        if numbered:
            reserved.append((_number(numbered.group(1)),seat['id']))
        for alias in _aliases(seat['name']):
            at=spoken.find(alias)
            if at>=0:
                matches.append((at,at+len(alias),seat['id']))
    for hit in _NUMBERED.finditer(spoken):
        number=_number(hit.group(1))
        if any(n==number and mid!=number for n,mid in reserved):
            return 'ambiguous',None
        matches.append((hit.start(),hit.end(),number))
    initial=[m for m in matches if m[0] in (0,offset)]
    # No spoken broadcasts. A group noun in an ordinary shared sentence
    # (e.g. "明天所有人到南门集合") is still useful meeting context.
    if '所有人' in spoken or '全体成员' in spoken:
        if (not sharing or initial or focus or
                re.match(r'^(?:请|请让|麻烦|呼叫|通知|提醒)?(?:所有人|全体成员)',spoken[offset:])):
            return 'ambiguous',None
    if focus and any(target!=focus for _,_,target in matches):
        return 'ambiguous',None
    if not initial:
        if not spoken or _NON_SPEECH.fullmatch(spoken):
            return 'incomplete',None
        if focus and len(spoken)>=2 and any(a['id']==focus for a in agents):
            return focus,raw
        return 'unaddressed',None
    _,end,target=max(initial,key=lambda m:m[1])
    # Reject collisions and group requests. "A, based on B's answer ..." has
    # one direct addressee, and only A may receive a mention.
    others=[m for m in matches if m[2]!=target]
    if not target or (others and not _cites_speaker(spoken,end,others,agents)):
        return 'ambiguous',None
    if not any(a['id']==target for a in agents):
        return 'unavailable',None
    rest=spoken[end:]
    if len(rest)<2 or _NON_SPEECH.fullmatch(rest) or rest in {'谢谢','谢谢了','好的','收到','明白','了解','你好','再见','辛苦了'}:
        return 'incomplete',None
    if rest.startswith(('说过','说了','说的','刚才说','刚刚说','刚才回答','告诉我说',
                        '提到','的发言','的回答','的意思','刚才提到','刚刚提到','认为','建议我们')):
        # ASR often removes the comma after the name. Keep reported speech
        # passive, except for a clear question about a named earlier subject.
        follow_up = raw.rstrip().endswith(('？','?')) and re.match(
            r'^刚(?:才|刚)(?:说|提到)的(?!是|指|什么).+?(?:哪|谁|何时|多少|几|如何|怎么|什么|能否|是否)',rest)
        if not follow_up:
            return ('unaddressed' if sharing and not focus else 'incomplete'),None
    suffix=raw[ends[end-1]:].lstrip(' \r\n\t，,、。！!？?：:；;')
    if not suffix:
        return 'incomplete',None
    return target,suffix
