"""Character timings → sentence and caption word timings (DS 5.4 step 5)."""

from __future__ import annotations

from fvs.script.markup import parse_script
from fvs.voice.timing import caption_words, joined, split_sentences, word_times


def even_alignment(text: str, seconds_per_char: float = 0.1) -> dict:
    return {"characters": list(text),
            "character_start_times_seconds": [i * seconds_per_char for i in range(len(text))],
            "character_end_times_seconds": [(i + 1) * seconds_per_char
                                            for i in range(len(text))]}


def test_word_times_from_characters() -> None:
    words = word_times(even_alignment("Hi  there."))
    assert [(w, round(s, 2), round(e, 2)) for w, s, e in words] == [
        ("Hi", 0.0, 0.2), ("there.", 0.4, 1.0)]


def test_pairs_take_the_time_of_their_spoken_words() -> None:
    (s,) = parse_script("It happens {1,000|one thousand} *times*.")
    words = caption_words(s.groups, even_alignment(s.spoken), 4.0)
    assert [w["word"] for w in words] == ["It", "happens", "1,000", "times."]
    one_thousand = (s.spoken.index("one") * 0.1, (s.spoken.index("thousand") + 8) * 0.1)
    assert (words[2]["start"], words[2]["end"]) == tuple(round(t, 3) for t in one_thousand)
    assert [w["emph"] for w in words] == [False, False, False, True]


def test_a_multiword_caption_shares_its_span() -> None:
    (s,) = parse_script("Visit {New York City|NYC} today.")
    words = caption_words(s.groups, even_alignment(s.spoken), 2.0)
    new, york, city = words[1:4]
    assert new["start"] == 0.6 and city["end"] == 0.9
    assert new["end"] == york["start"] and york["end"] == city["start"]


def test_caption_only_words_take_no_time() -> None:
    (s,) = parse_script("Look {→|} there.")
    words = caption_words(s.groups, even_alignment(s.spoken), 2.0)
    assert words[1]["word"] == "→" and words[1]["start"] == words[1]["end"] == words[0]["end"]


def test_word_count_mismatch_spreads_by_length() -> None:
    (s,) = parse_script("It costs {$5|five dollars} now.")
    alignment = even_alignment("It costs five-dollars now.")  # normalised into fewer words
    words = caption_words(s.groups, alignment, 3.0)
    assert [w["word"] for w in words] == ["It", "costs", "$5", "now."]
    assert words[0]["start"] == 0.0 and words[-1]["end"] == 2.6
    assert all(a["end"] <= b["start"] + 1e-9 for a, b in zip(words, words[1:], strict=False))


def test_sentences_join_into_one_text_with_their_spans() -> None:
    text, spans = joined(["Hi there.", " Bye. ", "Ok."])
    assert text == "Hi there. Bye. Ok."
    assert [text[a:b] for a, b in spans] == ["Hi there.", "Bye.", "Ok."]


def test_sentences_meet_in_the_middle_of_the_breath_between_them() -> None:
    text, spans = joined(["Hi there.", "Bye."])
    parts = split_sentences(even_alignment(text), spans, 1.4)
    # "Hi there." ends at 0.9 s, the space runs to 1.0 s, "Bye." starts at 1.0 s.
    assert [(round(a, 3), round(b, 3)) for a, b, _ in parts] == [(0.0, 0.95), (0.95, 1.4)]
    first, second = (own for _, _, own in parts)
    assert "".join(first["characters"]) == "Hi there."
    assert "".join(second["characters"]) == "Bye."
    # Each sentence's timings count from its own start.
    assert round(second["character_start_times_seconds"][0], 3) == 0.05
    assert [w for w, _, _ in word_times(second)] == ["Bye."]


def test_a_normalised_recording_is_split_in_proportion() -> None:
    text, spans = joined(["Ab.", "Cd."])  # 7 characters sent
    parts = split_sentences(even_alignment("Abc. Cde."), spans, 0.9)  # 9 came back
    assert len(parts) == 2 and parts[0][0] == 0 and parts[-1][1] == 0.9
    assert parts[0][1] == parts[1][0]


def test_voice_directions_take_no_caption_words_or_time() -> None:
    (s,) = parse_script("[excited] It is [laughs] here.")
    words = caption_words(s.groups, even_alignment(s.spoken), 3.0)
    assert [w["word"] for w in words] == ["It", "is", "here."]
    # The timings skip the bracketed text whether or not ElevenLabs returns it.
    here = s.spoken.index("here.")
    assert words[2]["start"] == round(here * 0.1, 3)
    bare = caption_words(s.groups, even_alignment("It is here."), 3.0)
    assert [w["word"] for w in bare] == ["It", "is", "here."]
    assert [w for w, _, _ in word_times(even_alignment(s.spoken))] == ["It", "is", "here."]


def test_a_direction_inside_a_pair_is_not_a_timed_word() -> None:
    (s,) = parse_script("Look {wow|[laughs] wow} there.")
    words = caption_words(s.groups, even_alignment(s.spoken), 3.0)
    wow = s.spoken.index("wow")
    assert [w["word"] for w in words] == ["Look", "wow", "there."]
    assert (words[1]["start"], words[1]["end"]) == (round(wow * 0.1, 3),
                                                     round((wow + 3) * 0.1, 3))
