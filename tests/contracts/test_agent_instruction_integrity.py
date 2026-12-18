import re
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


def test_openmontage_setup_asks_source_language_only() -> None:
    setup_path = REPO_ROOT.parent.parent / ".kilo" / "skills" / "openmontage-video-setup" / "SKILL.md"
    if not setup_path.is_file():
        import pytest
        pytest.skip("OpenMontage parent integration skills are not present in a standalone module checkout")
    text = setup_path.read_text(encoding="utf-8")
    step1 = text.split("## Step 1: Ask the setup questions", 1)[1].split("## Step 2:", 1)[0]
    questions = [
        re.sub(r"\s+", " ", match.group(1)).strip()
        for match in re.finditer(r"(?ms)^- (.*?)(?=^- |\Z)", step1)
    ]
    assert any(question.startswith("Source language:") for question in questions)
    language_questions = [
        question for question in questions
        if re.search(r"\b(?:source|target|translation|narration|production|audio)[ -]language\b", question, re.IGNORECASE)
    ]
    assert len(language_questions) == 1
    assert language_questions[0].startswith("Source language:")

    original_mistake = "- Languages: source language and, only when explicitly selected, an optional\n  target language for reviewed translation and/or narration."
    original_questions = [
        re.sub(r"\s+", " ", match.group(1)).strip()
        for match in re.finditer(r"(?ms)^- (.*?)(?=^- |\Z)", original_mistake)
    ]
    assert any(re.search(r"\b(?:target|translation|narration)[ -]language\b", question, re.IGNORECASE) for question in original_questions)


def test_openmontage_studio_instructions_exclude_translation_workflows() -> None:
    parent_root = REPO_ROOT.parent.parent
    relative_files = [
        "docs/agents/openmontage-kilo.md",
        "docs/adr/0002-openmontage-studio-workflow.md",
        "docs/adr/0003-prepare-narration-in-backlot.md",
        "docs/adr/0004-studio-approval-and-canonical-projections.md",
        "GLOSSARY.md",
        ".kilo/skills/openmontage-video-setup/SKILL.md",
        ".kilo/skills/openmontage-video-production/SKILL.md",
        ".kilo/skills/openmontage-provider-routes/SKILL.md",
    ]
    missing_parent_files = [path for path in relative_files if not (parent_root / path).is_file()]
    if missing_parent_files:
        import pytest
        pytest.skip("OpenMontage parent integration documents are not present in a standalone module checkout")
    instruction_files = [parent_root / path for path in relative_files]
    instruction_files.extend((REPO_ROOT / "skills/pipelines/openmontage-studio").glob("*.md"))
    instruction_files.extend([
        REPO_ROOT / "AGENT_GUIDE.md",
        REPO_ROOT / "skills/INDEX.md",
        REPO_ROOT / "docs/PROVIDERS.md",
        REPO_ROOT / "pipeline_defs/openmontage-studio.yaml",
        REPO_ROOT / "README.md",
    ])
    forbidden = re.compile(
        r"translat|target[_ -]?language|targetLanguage|reading[ -]preview|"
        r"production[ _-]?audio[ _-]?language|production[ _-]?language|"
        r"audio[ _-]?language|narration[ _-]?language|multi-language|"
        r"per[ -]language|language[ -]specific|language version|another language|other language",
        re.IGNORECASE,
    )
    generic_reference_files = {
        REPO_ROOT / "AGENT_GUIDE.md",
        REPO_ROOT / "skills/INDEX.md",
        REPO_ROOT / "docs/PROVIDERS.md",
        REPO_ROOT / "README.md",
    }
    unrelated_reference = re.compile(
        r"localization-dub|pipelines/localization-dub|translate into plain language|"
        r"video-translate|Video Translation|realtime translation integration|"
        r"Localization & Dub|Translate and dub your content",
        re.IGNORECASE,
    )
    provider_catalog_reference = re.compile(
        r"multi-language (?:identification|auto-detection)|other languages",
        re.IGNORECASE,
    )
    for path in instruction_files:
        text = path.read_text(encoding="utf-8")
        if path in generic_reference_files:
            retained_lines = []
            for line in text.splitlines():
                is_unrelated = unrelated_reference.search(line) or (
                    path == REPO_ROOT / "docs/PROVIDERS.md"
                    and provider_catalog_reference.search(line)
                )
                if is_unrelated:
                    assert not re.search(r"openmontage-studio|OpenMontage Studio", line), path
                    continue
                retained_lines.append(line)
            text = "\n".join(retained_lines)
        assert not forbidden.search(text), path


def test_openmontage_workflow_instructions_exclude_text_generation_routes() -> None:
    parent_root = REPO_ROOT.parent.parent
    skill_paths = [
        parent_root / ".kilo" / "skills" / skill / "SKILL.md"
        for skill in (
            "openmontage-video-setup",
            "openmontage-video-production",
            "openmontage-provider-routes",
        )
    ]
    if not all(path.is_file() for path in skill_paths):
        import pytest
        pytest.skip("OpenMontage parent integration skills are not present in a standalone module checkout")
    instruction_files = skill_paths
    instruction_files.extend((REPO_ROOT / "skills/pipelines/openmontage-studio").glob("*.md"))
    forbidden = re.compile(r"A6 text|a6_llm|llm_selector", re.IGNORECASE)
    for path in instruction_files:
        assert not forbidden.search(path.read_text(encoding="utf-8")), path


def test_openmontage_narration_stage_has_no_text_generation_provider() -> None:
    manifest = _read("pipeline_defs/openmontage-studio.yaml")
    narration_stage = manifest.split("  - name: narration_lines", 1)[1].split("  - name: scene_plan", 1)[0]
    assert "llm_selector" not in narration_stage
    assert "a6_llm" not in narration_stage
    director = _read("skills/pipelines/openmontage-studio/narration-director.md")
    assert "tts_selector" in director
