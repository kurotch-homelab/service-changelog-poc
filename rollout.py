"""Validate and present a publisher's rollout terms for one individual change."""
import re

from html_source import Problem


INSTRUCTIONS = """
各変更に rollout を必ず含める。導入方式に関係ない変更は null。それ以外は次のオブジェクト。
{"kind":"default_on|opt_in|mandatory","applies":"yes|no|unknown","audience":"","consequence":"",
 "choice":"","steps":"","cutoff":"","effective":""}
文の意味から分類する。default_on = 放置すると変更され、事前に拒否・旧設定維持を選べる。
「従来の設定を維持するには管理者が申請」「unless you decline」「to retain existing behavior」
など、opt-out という語が無くても拾う。自分で有効化した人だけが対象なら opt_in、
拒否手段がないと明記された変更なら mandatory。単なる機能提供やベータ公開は null。
applies は設定されたプラン・用途と対象範囲を比較。対象外は no、情報が足りなければ unknown。
audience（対象契約・利用者）、consequence（放置時の結果）、steps（辞退方法）、cutoff（辞退期限）、
effective（展開・発効日）の各値は、この変更の evidence 内の短い逐語引用（各220文字以内）。
不明は空文字。audience はリリース全体に共通する場合のみ notes の別の行から引用してよい。
default_on では choice に辞退・旧設定維持を選べることを示す原文を必ず引用する。
cutoff は辞退・旧設定維持の期限を結び付けた最小の句。「開始日」は辞退期限にしない。
時刻・タイムゾーン・年は補わない。effective は展開を示す句と日付を含める。
choice/steps/cutoff は default_on 以外では空文字。rollout があれば deadline_quote は空文字。
管理者の意思確認を提案し、辞退の実行や決定を代行しない。"""

APPLIES = {"yes": "対象", "no": "対象外", "unknown": "適用要確認"}
KIND = {"default_on": "辞退しない場合に適用", "opt_in": "申込制", "mandatory": "必須変更"}
DATE = (r"(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}|(?:\d{4}年)?\d{1,2}月\d{1,2}日|"
        r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2}\b|"
        r"\b\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\b)")
CHOICE = (r"declin|keep|retain|defer|disable|turn off|opt.out|request|submit|choose|selection|"
          r"unless|contact|notify|respond|let us know|hear from|prefer|preserve|"
          r"選択|希望|辞退|維持|申請|拒否|停止|無効|見送|連絡")
RELATIVE_LIMIT = (r"within \d+ (?:business )?(?:days?|weeks?|hours?)\b|"
                  r"before (?:the )?(?:rollout|activation|launch)\b|"
                  r"\d+(?:営業日|日|週間|時間)以内|(?:適用|展開|有効化)開始前")


def validate(value, evidence, notes):
    if value is None:
        return None
    if (not isinstance(value, dict) or not isinstance(value.get("kind"), str)
            or not isinstance(value.get("applies"), str) or value["kind"] not in KIND or value["applies"] not in APPLIES):
        raise Problem("invalid rollout classification")
    result = {key: value[key] for key in ("kind", "applies")}
    for key in ("audience", "consequence", "choice", "steps", "cutoff", "effective"):
        quote = value.get(key)
        source = notes if key == "audience" else evidence
        if not isinstance(quote, str) or len(quote) > 220 or quote not in source:
            raise Problem("ungrounded rollout terms")
        result[key] = quote.strip()
    if not result["consequence"]:
        raise Problem("rollout requires source evidence for its consequence")
    if not result["audience"] and result["applies"] != "unknown":
        raise Problem("missing applicability evidence")
    if result["kind"] == "default_on" and not result["choice"]:
        raise Problem("missing evidence of a choice")
    if result["kind"] != "default_on" and any(result[key] for key in ("choice", "steps", "cutoff")):
        raise Problem("unexpected decline terms")
    cutoff = result["cutoff"]
    if cutoff:
        # A quoted launch date alone never establishes a deadline. Accept only
        # a single dated clause tying a choice to a time limit.
        clauses = re.split(r"[。;；!?\n]|\.\s+(?=[A-Z])", cutoff)
        timed_choice = (rf"(?:{CHOICE})(?:(?!rollout|roll out|launch|effective|enable automatically)"
                        rf"[^,;。]){{0,110}}\b(?:by|before|until|no later than)\s+"
                        rf"(?:\d{{1,2}}(?::\d{{2}})?\s*(?:am|pm|UTC|JST|PST|PDT|EST|EDT|on|\s){{0,8}})?{DATE}|"
                        rf"{DATE}(?:\s*[0-9:時分半午前後 JSTUTC（）()]+)?\s*まで|"
                        rf"(?:deadline|締切|期限).{{0,16}}{DATE}")
        dates = re.findall(DATE, cutoff, re.I)
        boundary = timed_choice if dates else RELATIVE_LIMIT
        valid = any(re.search(CHOICE, part, re.I) and re.search(boundary, part, re.I) for part in clauses)
        if not valid or len(dates) > 1 or cutoff == result["effective"]:
            result["cutoff"] = ""
    effective = result["effective"]
    if effective and (not re.search(DATE, effective, re.I) or
                      not re.search(r"roll|launch|start|effective|begin|from|enable|switch|展開|適用|開始|有効|移行",
                                    effective, re.I)):
        result["effective"] = ""
    return result


def headline(terms):
    if terms["kind"] == "default_on" and terms["applies"] == "yes":
        return "要判断"
    return KIND[terms["kind"]] + "・" + APPLIES[terms["applies"]]


def details(terms):
    lines = ["対象（原文）　" + (terms["audience"] or "記載なし"),
             "未対応時（原文）　" + terms["consequence"]]
    if terms["kind"] == "default_on":
        if not any(terms["choice"] in terms[k] for k in ("consequence", "steps", "cutoff")):
            lines.append("選択条件（原文）　" + terms["choice"])
        lines += ["辞退方法（原文）　" + (terms["steps"] or "記載なし"),
                  "辞退期限（原文）　" + (terms["cutoff"] or "明示なし・要確認")]
    lines.append("展開・発効（原文）　" + (terms["effective"] or "明示なし"))
    return "\n".join(lines)
