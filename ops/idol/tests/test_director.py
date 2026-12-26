#!/usr/bin/env python3
"""A suggestion's promise (director.py): whatever is spoken stands in straight marks ("…") and
is read by H3's stage as exactly that speech, however the small model
misbehaves. The model is scripted; this proves the code around it."""
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import director  # noqa: E402
import h3gen  # noqa: E402

ACTION = "The cat jumps up. The dog's tail wags."
WORDS = {ACTION: "Die Katze springt auf. Der Schwanz des Hundes wedelt.", "The cat says:": "Die Katze sagt:",
         "A voice says:": "Eine Stimme sagt:", "Come on, let's go!": "Komm, wir gehen!"}


LOW = re.compile("[„“”‟«»‚‘‹›]")
marked = lambda left, right: lambda t: re.sub('"([^"]*)"', left + r"\1" + right, t)


def run(ideas, whole=None, words=WORDS, **asked):
    """One suggestion: the ideas in turn, and how the whole text comes back translated."""
    ideas, calls = [dict({"sounds": ["wind"]}, **one) for one in ideas], []

    def ask(messages, limit, **options):
        text = messages[-1]["content"]
        if "response_format" in options:
            calls.append("idea")
            return json.dumps(ideas.pop(0))
        calls.append(text)
        if text in words:
            return words[text]
        action, _, speech = text.partition("\n")
        who, _, line = speech.partition(" says: ")
        good = "%s\n%s sagt: %s" % (words[action], words[who + " says:"].removesuffix(" sagt:"), '"%s"' % words.get(line.strip('"'), "Los!"))
        assert not LOW.search(json.dumps(messages, ensure_ascii=False)), messages   # nor is the model shown any
        return whole(good) if whole else good
    text = director.write(dict({"mode": "words", "seconds": 5}, **asked), [], 0, ask)
    assert text and not LOW.search(text), text
    return text, calls


def main():
    idea = {"action": ACTION, "speaker": "the cat", "line": "Come on, let's go!"}
    good = 'Die Katze springt auf. Der Schwanz des Hundes wedelt. Die Katze sagt: "Komm, wir gehen!" Geräusche: Wind.'
    text, calls = run([idea])
    assert text == good and len(calls) == 2, (text, calls)
    assert h3gen.spoken_lines(text) == ["Komm, wir gehen!"]
    # However the translation treats the marks, they are there in the end.
    for name, whole in {"lost": marked("", ""), "low": marked("„", "“"), "high": marked("“", "”"), "mixed": marked("„", '"'),
                        "guillemets": marked("»", "«"), "french": marked("«", "»"), "single": marked("‚", "‘"), "one missing": marked('"', ""), "indirect": lambda t: t.split("\n")[0] + " Die Katze sagt, dass sie gehen.",
                        "gone": lambda t: t.split("\n")[0], "twice": lambda t: t + '\nDer Hund sagt: "Wuff!"',
                        "one line": lambda t: t.replace("\n", " "), "words after": lambda t: t + " Komm schon!"}.items():
        assert run([idea], whole)[0] == good, (name, run([idea], whole))
    # The model puts marks of its own around or into the line, or names nobody.
    for line in ('"Come on, let\'s go!"', "'Come on, let's go!'", "„Come on, let's go!“", "Come “on”, let's go!"):
        assert run([dict(idea, line=line)])[0] == good, line
    for speaker in ("", "none", "nobody"):
        assert 'Eine Stimme sagt: "Komm, wir gehen!"' in run([dict(idea, speaker=speaker)])[0]
    # Speech in the action: another idea is asked for, three times at most, then that part goes.
    for bad in ("The cat jumps up. It says hello there.", 'The cat jumps up. It nods: "Stop! Go away."', "The cat jumps up. It mouths 'stop it' twice.",
                "The cat jumps up. She whispers come here. Then you follow me."):
        text, calls = run([dict(idea, action=bad), idea])
        assert text == good and calls.count("idea") == 2, (bad, text)
        text, calls = run([dict(idea, action=bad)] * 3, words=dict(WORDS, **{"The cat jumps up.": "Die Katze springt auf."}))
        assert text == 'Die Katze springt auf. Die Katze sagt: "Komm, wir gehen!" Geräusche: Wind.' and calls.count("idea") == 3, (bad, text)
    # Nobody speaks: no marks and nothing that H3 would take for speech, also when the translation adds some.
    silent = "Die Katze springt auf. Der Schwanz des Hundes wedelt. Geräusche: Wind."
    for line in ("", "none", "...", "Nothing."):
        text = run([dict(idea, line=line)], words=dict(WORDS, **{ACTION: WORDS[ACTION] + " Sie ruft: „Hopp!“"}))[0]
        assert text == silent and h3gen.spoken_lines(text) == [], text
    # Another version of a text: its own words stay, however they were marked, also when the model leaves the line out.
    for instead in ("Er sagt: „Ist das kalt heute!“", 'Er sagt: "Ist das kalt heute!"', "Er sagt »Ist das kalt heute!«", "Er sagt: «Ist das kalt heute!»", "Er sagt: “Ist das kalt heute!”", "Er sagt: Ist das kalt heute!",
                    "The man (S1) says: <d>[German] Ist das kalt heute!</d>"):
        for one in (idea, dict(idea, line="", speaker="")):
            text = run([one], instead=instead)[0]
            assert h3gen.spoken_lines(text) == ["Ist das kalt heute!"] and 'sagt: "Ist das kalt heute!"' in text, (instead, text)
    assert director.own_speech("Die Katze schreit laut.") == ""
    assert run([dict(idea, line="", sounds=["a scream", "murmuring"])])[0].endswith("wedelt. Geräusche: ein Schrei, Gemurmel.")
    # From words alone the text says who and what is there; what the owner typed is worked out, its spoken words word for word.
    seen = dict(WORDS, **{"A black cat sits on a wall. " + ACTION: "Eine schwarze Katze sitzt auf einer Mauer. " + WORDS[ACTION]})
    text = run([dict(idea, scene="A black cat sits on a wall")], words=seen)[0]
    assert text == "Eine schwarze Katze sitzt auf einer Mauer. " + good, text
    # Words shown in the scene are no scene: asked for again, and at last left out, never the whole idea.
    sign = dict(idea, scene="A sign reads 'My place!' on a wall.")
    text, calls = run([sign, dict(idea, scene="A black cat sits on a wall.")], words=seen)
    assert calls.count("idea") == 2 and text.startswith("Eine schwarze Katze"), (text, calls)
    assert run([sign] * 3)[0] == good
    for wish in ("Katze sagt: „Mir ist kalt!“", 'Katze sagt: "Mir ist kalt!"', "Katze sagt »Mir ist kalt!«"):
        for mode in ("words", "picture", "continue"):
            text = run([dict(idea, line="", speaker="")], wish=wish, mode=mode)[0]
            assert h3gen.spoken_lines(text) == ["Mir ist kalt!"] and '"Mir ist kalt!"' in text, (wish, text)
            told = director.question({"mode": mode, "wish": wish}, 1)
            assert 'Katze sagt' in told and '"Mir ist kalt!"' in told and not LOW.search(told), told
    assert "Invent" in director.question({"mode": "words"}, 0) and "Invent" not in director.question({"mode": "words", "wish": "Schnee"}, 0)
    # The last gate: a text with speech outside the marks is no suggestion.
    assert director.quoted(good) and director.quoted(silent)
    for bad in ("Die Katze sagt: Hopp!", "Sie ruft hallo.", 'Sie sagt: "Hopp!" und fragt: Wer da?', 'Sie sagt: "Hopp!', "Sie sagt: „Hopp!“", "Sie sagt: “Hopp!”",
                "Sie sagt: »Hopp!«", "Sie sagt: «Hopp!»", 'Sie sagt: „Hopp!"', 'Sie sagt: "„Hopp!“"'):
        assert not director.quoted(bad), bad
    # A part that goes on shows something happening, not what it looks "as if": such an idea is asked for again.
    vague = "She holds the bottle as if she could read it."
    text, calls = run([{"action": vague, "speaker": "", "line": ""}, {"action": ACTION, "speaker": "", "line": ""}], mode="continue", earlier=["Eine Katze sitzt da. Sie sagt: „Na?“"])
    assert calls.count("idea") == 2 and text.startswith(WORDS[ACTION]), (text, calls)
    print("ok")


if __name__ == "__main__":
    main()
