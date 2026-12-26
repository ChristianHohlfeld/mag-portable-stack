#!/usr/bin/env python3
"""A suggestion's promise (director.py): whatever is spoken stands in straight marks ("…") and
is read by H3's stage as exactly that speech, however the model
misbehaves. The model is scripted; this proves the code around it."""
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import director  # noqa: E402
import h3gen  # noqa: E402

ACTION = "Die Katze springt auf. Der Schwanz des Hundes wedelt."
LOW = re.compile("[„“”‟«»‚‘‹›]")


def run(ideas, proof=lambda t: t, **asked):
    """One suggestion from the ideas in turn, how it comes back proofread, and how many ideas were asked for."""
    ideas, calls = [dict({"geräusche": ["Wind"]}, **one) for one in ideas], []

    def ask(messages, limit, **options):
        assert not LOW.search(json.dumps(messages, ensure_ascii=False)), messages   # nor is the model shown any
        if "response_format" not in options:
            return proof(messages[-1]["content"])
        fields = options["response_format"]["json_schema"]["schema"]["properties"]
        assert set(ideas[0]) <= set(fields) | {"szene", "kamera"}, fields
        calls.append(fields)
        return json.dumps(ideas.pop(0))
    text = director.write(dict({"mode": "words", "seconds": 5}, **asked), [], 0, ask)
    assert text and not LOW.search(text), text
    return text, calls


def main():
    idea = {"handlung": ACTION, "sprecher": "die Katze", "satz": "Komm, wir gehen!"}
    good = ACTION + ' Die Katze sagt: "Komm, wir gehen!" Geräusche: Wind.'
    text, calls = run([idea])
    assert text == good and len(calls) == 1, (text, calls)
    assert h3gen.spoken_lines(text) == ["Komm, wir gehen!"]
    # The model puts marks of its own around or into the line, or names nobody.
    for line in ('"Komm, wir gehen!"', "'Komm, wir gehen!'", "„Komm, wir gehen!“", "»Komm, wir gehen!«", "‚Komm, wir gehen!‘", "Komm, “wir” gehen!"):
        assert run([dict(idea, satz=line)])[0] == good, line
    for speaker in ("", "niemand", "None"):
        assert 'Eine Stimme sagt: "Komm, wir gehen!"' in run([dict(idea, sprecher=speaker)])[0]
    for speaker in ("Die Katze sagt:", "die Katze:", "„die Katze“"):
        assert run([dict(idea, sprecher=speaker)])[0] == good, speaker
    # A slip is mended; an answer that is no correction changes nothing, and marks or speech never come in by it.
    slip = dict(idea, handlung=ACTION.replace("Der Schwanz", "Das Schwanz"))
    assert run([slip], lambda t: t.replace("Das Schwanz", "Der Schwanz"))[0] == good
    for name, proof in {"nothing": lambda t: "", "talk": lambda t: "Hier ist der Text:\n" + t, "one line": lambda t: t.replace("\n", " "), "longer": lambda t: t.replace("springt auf.", "springt auf. Und dann läuft sie über den Hof."),
                        "speech": lambda t: t.replace("springt auf", "ruft: „Los!“"), "marks": lambda t: t.replace("Komm, wir gehen!", "„Komm, wir gehen!“")}.items():
        assert run([idea], proof)[0] == good, (name, run([idea], proof))
    assert '"Mir is kalt!"' in run([idea], lambda t: t.replace("Mir is", "Mir ist"), wish='Katze sagt: "Mir is kalt!"')[0]   # the owner's own words are his
    # Speech in the action: another idea is asked for, three times at most, then that part goes.
    for bad in ("Die Katze springt auf. Sie sagt hallo.", "Die Katze springt auf. Sie nickt: „Halt! Geh weg!“", "Die Katze springt auf. Sie formt 'Lass das' mit dem Maul.",
                "Die Katze springt auf. Sie flüstert etwas. Dann läuft sie los."):
        text, calls = run([dict(idea, handlung=bad), idea])
        assert text == good and len(calls) == 2, (bad, text)
        text, calls = run([dict(idea, handlung=bad)] * 3)
        assert text == 'Die Katze springt auf. Die Katze sagt: "Komm, wir gehen!" Geräusche: Wind.' and len(calls) == 3, (bad, text)
    # Nobody speaks: no marks and nothing that H3 would take for speech.
    silent = ACTION + " Geräusche: Wind."
    for line in ("", "niemand", "...", "Nichts."):
        text = run([dict(idea, satz=line)])[0]
        assert text == silent and h3gen.spoken_lines(text) == [], text
    # Another version of a text: its own words stay, however they were marked, also when the model leaves the line out.
    for instead in ("Er sagt: „Ist das kalt heute!“", 'Er sagt: "Ist das kalt heute!"', "Er sagt »Ist das kalt heute!«", "Er sagt: «Ist das kalt heute!»", "Er sagt: “Ist das kalt heute!”", "Er sagt: Ist das kalt heute!",
                    "The man (S1) says: <d>[German] Ist das kalt heute!</d>"):
        for one in (idea, dict(idea, satz="", sprecher="")):
            text = run([one], instead=instead)[0]
            assert h3gen.spoken_lines(text) == ["Ist das kalt heute!"] and 'sagt: "Ist das kalt heute!"' in text, (instead, text)
    assert director.own_speech("Die Katze schreit laut.") == ""
    # Sounds are the model's own words, but never speech, marks or a second list.
    text = run([dict(idea, satz="", **{"geräusche": ["das Knarren der Dielen.", "Sie ruft: „Hopp!“", "das Knarren der Dielen"]})])[0]
    assert text == ACTION + " Geräusche: das Knarren der Dielen.", text
    # A field cut off at its limit loses the half sentence, never the whole ones.
    assert run([dict(idea, handlung=ACTION + " Dann läuft sie zur")])[0] == good
    # The scene comes first and the camera after the action; words shown or spoken there are asked for again and at last left out.
    whole = dict(idea, szene="Eine schwarze Katze sitzt auf einer Mauer", kamera="Die Kamera gleitet näher.")
    text = run([whole])[0]
    assert text == "Eine schwarze Katze sitzt auf einer Mauer. " + ACTION + ' Die Kamera gleitet näher. Die Katze sagt: "Komm, wir gehen!" Geräusche: Wind.', text
    sign = dict(idea, szene="Auf einem Schild steht 'Mein Platz!' an der Mauer.")
    text, calls = run([sign, whole])
    assert len(calls) == 2 and text.startswith("Eine schwarze Katze"), (text, calls)
    assert run([sign] * 3)[0] == good
    # From words alone somebody has to say who is there; a part that goes on keeps its camera and its story.
    fields = {mode: set(run([idea], mode=mode)[1][0]) for mode in ("words", "picture", "continue")}
    assert "szene" in fields["words"] and "szene" not in fields["picture"] | fields["continue"], fields
    assert "kamera" in fields["words"] & fields["picture"] and "kamera" not in fields["continue"] and "wendung" in fields["continue"], fields
    # What the owner typed is worked out, its spoken words word for word.
    for wish in ("Katze sagt: „Mir ist kalt!“", 'Katze sagt: "Mir ist kalt!"', "Katze sagt »Mir ist kalt!«"):
        for mode in ("words", "picture", "continue"):
            text = run([dict(idea, satz="", sprecher="")], wish=wish, mode=mode)[0]
            assert h3gen.spoken_lines(text) == ["Mir ist kalt!"] and '"Mir ist kalt!"' in text, (wish, text)
            told = director.question({"mode": mode, "wish": wish}, 1)
            assert 'Katze sagt' in told and '"Mir ist kalt!"' in told and not LOW.search(told), told
    assert "Erfinde" in director.question({"mode": "words"}, 0) and "Erfinde" not in director.question({"mode": "words", "wish": "Schnee"}, 0)
    # The last gate: a text with speech outside the marks is no suggestion.
    assert director.quoted(good) and director.quoted(silent)
    for bad in ("Die Katze sagt: Hopp!", "Sie ruft hallo.", 'Sie sagt: "Hopp!" und fragt: Wer da?', 'Sie sagt: "Hopp!', "Sie sagt: „Hopp!“", "Sie sagt: “Hopp!”",
                "Sie sagt: »Hopp!«", "Sie sagt: «Hopp!»", 'Sie sagt: „Hopp!"', 'Sie sagt: "„Hopp!“"'):
        assert not director.quoted(bad), bad
    # Something happens, not what it looks "as if": such an idea is asked for again.
    text, calls = run([dict(idea, handlung="Sie hält die Flasche, als ob sie lesen könnte."), idea], mode="continue", earlier=["Eine Katze sitzt da. Sie sagt: „Na?“"])
    assert len(calls) == 2 and text == good, (text, calls)
    print("ok")


if __name__ == "__main__":
    main()
