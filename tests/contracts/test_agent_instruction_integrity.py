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


def test_openmontage_simple_workflow_requires_full_narration_studio_confirmation() -> None:
    parent_root = REPO_ROOT.parent.parent
    skill_path = parent_root / ".kilo" / "skills" / "openmontage-video" / "SKILL.md"
    director_path = REPO_ROOT / "skills/pipelines/openmontage-simple/narration-director.md"
    if not skill_path.is_file():
        import pytest
        pytest.skip("OpenMontage parent integration skills are not present in a standalone module checkout")
    text = skill_path.read_text(encoding="utf-8")
    director = director_path.read_text(encoding="utf-8")
    manifest = _read("pipeline_defs/openmontage-simple.yaml")
    narration_stage = manifest.split("  - name: narration_lines", 1)[1].split("  - name: scene_plan", 1)[0]
    assert "optional: true" not in narration_stage
    assert "human_approval_default: false" in narration_stage
    assert "coherent monolingual source script" in text
    assert "Ask only for missing information" in text
    assert "Sinhala (`si`) production translation" in text
    assert "Sinhala (`si`) production translation" in director
    assert "Production translation requires its own explicit route and consent" in text
    assert "Production translation is a separate paid language operation with its own explicit consent" in director
    assert "Translated text is the recording source while the original remains available" in text
    assert "Open via Narration Studio" in text
    assert "full Narration Studio" in director
    assert "Source-only Skip is not available" in director
    assert "source-only Skip is not a supported bypass" in text
    assert "This is a mandatory workflow pause; this is not an approval wait, an approval request, or an approval receipt" in text
    assert "every stage has `human_approval_default: false`" in text
    assert "Advanced Studio mode (explicit opt-in)" in text


def test_openmontage_studio_instructions_exclude_translation_workflows() -> None:
    parent_root = REPO_ROOT.parent.parent
    relative_files = [
        "docs/agents/openmontage-kilo.md",
        "docs/adr/0002-openmontage-studio-workflow.md",
        "docs/adr/0003-prepare-narration-in-backlot.md",
        "docs/adr/0004-studio-approval-and-canonical-projections.md",
        ".kilo/skills/openmontage-provider-routes/SKILL.md",
        ".kilo/skills/openmontage-video/references/studio-contract.md",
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
    unified_skill_path = parent_root / ".kilo/skills/openmontage-video/SKILL.md"
    if not unified_skill_path.is_file():
        import pytest
        pytest.skip("OpenMontage parent integration skills are not present in a standalone module checkout")
    unified_skill = unified_skill_path.read_text(encoding="utf-8")
    advanced_heading = "## Advanced Studio mode (explicit opt-in)"
    assert advanced_heading in unified_skill
    advanced_skill_text = unified_skill.split(advanced_heading, 1)[1]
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
    assert not forbidden.search(advanced_skill_text), unified_skill_path


def test_openmontage_workflow_instructions_exclude_text_generation_routes() -> None:
    parent_root = REPO_ROOT.parent.parent
    skill_paths = [
        parent_root / ".kilo" / "skills" / skill / "SKILL.md"
        for skill in (
            "openmontage-video",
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
