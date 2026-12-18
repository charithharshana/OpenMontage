from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]


def _read(relative_path: str) -> str:
    return (REPO_ROOT / relative_path).read_text(encoding="utf-8")


def test_music_plans_discover_all_music_capabilities() -> None:
    instruction_files = [
        "AGENT_GUIDE.md",
        "skills/pipelines/cinematic/idea-director.md",
        "skills/pipelines/cinematic/proposal-director.md",
        "skills/pipelines/documentary-montage/idea-director.md",
        "skills/pipelines/explainer/proposal-director.md",
    ]

    for relative_path in instruction_files:
        text = _read(relative_path)
        for capability in ("music_library", "music_search", "music_generation"):
            assert f'get_by_capability("{capability}")' in text, (
                f"{relative_path} omits the {capability!r} music source"
            )


def test_explainer_directors_do_not_reference_fictitious_submit_functions() -> None:
    for stage in ("idea", "script", "scene"):
        text = _read(f"skills/pipelines/explainer/{stage}-director.md")
        assert "handle_explainer_" not in text


def test_openmontage_setup_asks_source_language_only_and_excludes_reading_translation_from_handoff() -> None:
    import re

    setup_path = REPO_ROOT.parent.parent / ".kilo" / "skills" / "openmontage-video-setup" / "SKILL.md"
    if not setup_path.is_file():
        import pytest
        pytest.skip("OpenMontage parent integration skills are not present in a standalone module checkout")
    text = setup_path.read_text(encoding="utf-8")
    step1 = text.split("## Step 1: Ask the setup questions", 1)[1].split("## Step 2:", 1)[0]
    assert "Source language:" in step1
    questions = [
        re.sub(r"\s+", " ", match.group(1)).strip()
        for match in re.finditer(r"(?ms)^- (.*?)(?=^- |\Z)", step1)
    ]
    assert any(question.startswith("Source language:") for question in questions)
    assert not any(re.search(r"\b(?:target|translation|narration)[ -]language\b", question, re.IGNORECASE) and not question.startswith("Source language:") for question in questions)
    original_mistake = "- Languages: source language and, only when explicitly selected, an optional\n  target language for reviewed translation and/or narration."
    original_questions = [
        re.sub(r"\s+", " ", match.group(1)).strip()
        for match in re.finditer(r"(?ms)^- (.*?)(?=^- |\Z)", original_mistake)
    ]
    assert any(re.search(r"\b(?:target|translation|narration)[ -]language\b", question, re.IGNORECASE) for question in original_questions)

    brief = text.split("## Step 6: Brief and proposal gate", 1)[1].split("## Step 7:", 1)[0]
    assert "source language" in brief
    assert "Do not add target" in brief

    handoff = text.split("After the applicable Studio approvals, hand off to", 1)[1].split("## Completion criteria", 1)[0]
    assert "Never include a reading-preview language or result" in handoff
    assert "optional target language" not in handoff
    assert "reading translation\nis neither required nor reported" in handoff


def test_openmontage_reading_preview_is_not_a_stage_provider_route() -> None:
    manifest = _read("pipeline_defs/openmontage-studio.yaml")
    narration_stage = manifest.split("  - name: narration_lines", 1)[1].split("  - name: scene_plan", 1)[0]
    assert "llm_selector" not in narration_stage
    assert "a6_llm" not in narration_stage
    director = _read("skills/pipelines/openmontage-studio/narration-director.md")
    assert "Script reading translation is not a reason to use this director" in director
    assert "Do not initiate, request, or require A6 in this stage" in director
    assert "source audio by default" in director.lower()
