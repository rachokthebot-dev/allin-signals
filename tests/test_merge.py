from allin_signals.transcribe import merge


def w(s, e, text):
    return {"s": s, "e": e, "w": text}


def test_words_follow_speaker_turns():
    words = [w(0, .5, " Hello"), w(.5, 1, " there."), w(1.2, 1.6, " Hi"), w(1.6, 2, " Jason.")]
    turns = [{"s": 0, "e": 1.1, "spk": "A"}, {"s": 1.1, "e": 3, "spk": "B"}]
    segs = merge(words, turns)
    assert [(s["speaker"], s["text"]) for s in segs] == [("A", "Hello there."), ("B", "Hi Jason.")]


def test_word_in_no_turn_keeps_previous_speaker():
    words = [w(0, .5, " Yes"), w(5, 5.4, " right")]
    turns = [{"s": 0, "e": 1, "spk": "A"}]
    segs = merge(words, turns, max_gap=10)
    assert len(segs) == 1 and segs[0]["speaker"] == "A"


def test_long_pause_starts_new_segment():
    words = [w(0, .5, " One"), w(4, 4.5, " two")]
    turns = [{"s": 0, "e": 5, "spk": "A"}]
    assert len(merge(words, turns)) == 2
