from pathlib import Path

import pytest

from html_mcp_web import config as config_module
from html_mcp_web.config import (
    Config,
    add_artifact,
    create_config,
    find_alias,
    find_config,
    get_guideline_files,
    get_main_file,
    get_template_dir,
    load_config,
)


def test_missing_config_explains_project_setup(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(FileNotFoundError, match="html-mcp-web init --name talk --layout slides"):
        load_config()


def artifact(layout: str = "slides", main: str = "artifact.html", **values) -> dict:
    return {"layout": layout, "main": main, **values}


def test_create_and_find_config_from_child(tmp_path: Path) -> None:
    main = tmp_path / "artifact.html"
    main.write_text("<p>artifact</p>", encoding="utf-8")
    config_path = create_config(name="talk", layout="slides", main="artifact.html", port=9001,
                                output_path=tmp_path / ".html-mcp-web.yaml")
    child = tmp_path / "nested"
    child.mkdir()

    assert find_config(child) == config_path
    config = load_config(config_path)
    assert list(config.artifacts) == ["talk"]
    assert config.artifacts["talk"].layout == "slides"
    assert config.artifacts["talk"].main == "artifact.html"
    assert config.port == 9001
    assert get_main_file(config, "talk") == main


def test_create_refuses_to_overwrite(tmp_path: Path) -> None:
    target = tmp_path / ".html-mcp-web.yaml"
    target.write_text("artifacts: {}\n", encoding="utf-8")
    with pytest.raises(FileExistsError):
        create_config(name="talk", layout="report", output_path=target)


def test_config_requires_artifacts() -> None:
    with pytest.raises(ValueError, match="non-empty"):
        Config.from_dict({"port": 8765})


def test_config_rejects_non_html_main() -> None:
    with pytest.raises(ValueError, match="HTML"):
        Config.from_dict({"artifacts": {"report": artifact("report", "report.md")}})


def test_config_requires_supported_layout() -> None:
    with pytest.raises(ValueError, match="requires layout"):
        Config.from_dict({"artifacts": {"brief": {"main": "brief.html"}}})
    with pytest.raises(ValueError, match=r"document, slides or paper \(written report\)"):
        Config.from_dict({"artifacts": {"brief": artifact("book")}})


def test_template_requires_content() -> None:
    with pytest.raises(ValueError, match="together"):
        Config.from_dict({"artifacts": {"slides": artifact(template="neutral-slides")}})


def test_template_content_must_differ_from_main() -> None:
    with pytest.raises(ValueError, match="differ"):
        Config.from_dict({"artifacts": {"slides": artifact(main="slides.html", template="neutral-slides", content="slides.html")}})


def test_multiple_artifacts_round_trip() -> None:
    config = Config.from_dict({"artifacts": {
        "slides": artifact(main="deck/slides.html", template="neutral-slides", content="deck/content.html"),
        "report": artifact("report", "paper/report.html", template="neutral-report", content="paper/content.html"),
    }})
    data = config.to_dict()
    assert list(data["artifacts"]) == ["slides", "report"]
    assert Config.from_dict(data).artifacts["report"].template == "neutral-report"


def test_two_artifacts_never_share_a_folder() -> None:
    """Decks whose files shared a folder were taken for one another, so two artifacts with a
    content or main file in one folder stop the configuration, naming both and the folder."""
    with pytest.raises(ValueError, match="artifacts 'first' and 'second' keep their files in one folder, 'decks'"):
        Config.from_dict({"artifacts": {
            "first": artifact(main="decks/first.html"),
            "second": artifact(main="other/second.html", template="neutral-slides", content="decks/second.html"),
        }})


def test_unknown_keys_fail() -> None:
    with pytest.raises(ValueError, match="unknown configuration keys"):
        Config.from_dict({"artifacts": {"slides": artifact()}, "main": "old.html"})
    with pytest.raises(ValueError, match="unknown keys"):
        Config.from_dict({"artifacts": {"slides": artifact(extra=True)}})
    # The alias is the artifact's one name, so there is no other to give it.
    with pytest.raises(ValueError, match="unknown keys: label"):
        Config.from_dict({"artifacts": {"slides": artifact(label="Slides")}})


def test_agents_names_the_agents_the_bell_can_call_beside_the_session_listening() -> None:
    """Each agent under agents has the client names that wait in its lane, its own name when
    none is given, and the models and efforts a press picks from; another shape fails."""
    config = Config.from_dict({"artifacts": {"slides": artifact()}, "agents": {"second": None, "third": {
        "clients": ["third", "other"], "efforts": ["low", "high"]}}})
    assert config.agents == {"second": {"clients": ["second"], "models": [], "efforts": []},
                             "third": {"clients": ["third", "other"], "models": [], "efforts": ["low", "high"]}}
    assert Config.from_dict(config.to_dict()).agents == config.agents
    assert "agents" not in Config.from_dict({"artifacts": {"slides": artifact()}}).to_dict()
    for wrong in (["second"], {"Second": None}, {"second": {"models": "large"}}, {"second": {"tools": []}}):
        with pytest.raises(ValueError, match="agents must be names"):
            Config.from_dict({"artifacts": {"slides": artifact()}, "agents": wrong})


def test_an_artifact_is_found_by_its_alias_or_the_path_of_its_files(tmp_path: Path) -> None:
    config = Config.from_dict({"artifacts": {
        "Draft 2/3 (초안)": artifact(main="deck/deck.html", template="neutral-slides", content="deck/content.html"),
        "notes": artifact("report", "notes/notes.html"),
    }}, config_path=tmp_path / ".html-mcp-web.yaml")
    for name in ("Draft 2/3 (초안)", "deck/deck.html", "deck/content.html", str(tmp_path / "deck" / "content.html")):
        assert find_alias(config, name) == "Draft 2/3 (초안)"
    assert find_alias(config, "notes/notes.html") == "notes"
    with pytest.raises(ValueError, match="unknown artifact: deck.html. The artifacts are 'Draft 2/3 \\(초안\\)', 'notes'"):
        find_alias(config, "deck.html")


def test_an_alias_is_any_name_without_space_at_its_ends() -> None:
    assert list(Config.from_dict({"artifacts": {"Draft 2/3 (초안)": artifact()}}).artifacts) == ["Draft 2/3 (초안)"]
    for alias in ("", " Draft", "Draft "):
        with pytest.raises(ValueError, match="must not be empty or start or end with a space"):
            Config.from_dict({"artifacts": {alias: artifact()}})


def test_artifact_main_files_are_unique() -> None:
    with pytest.raises(ValueError, match="unique"):
        Config.from_dict({"artifacts": {
            "first": artifact(main="same.html"),
            "second": artifact("report", main="same.html"),
        }})


def test_artifact_files_sit_under_the_config_folder(tmp_path: Path) -> None:
    config_path = tmp_path / "project" / ".html-mcp-web.yaml"
    config = Config.from_dict({"artifacts": {"slides": artifact(main="decks/talk/slides.html")}}, config_path)
    assert get_main_file(config, "slides") == tmp_path / "project" / "decks" / "talk" / "slides.html"
    for files in ({"main": "../elsewhere/slides.html"},
                  {"template": "neutral", "content": "/elsewhere/content.html"}):
        with pytest.raises(ValueError, match="config's folder or a subfolder"):
            Config.from_dict({"artifacts": {"slides": artifact(**files)}}, config_path)


def test_template_name_is_validated() -> None:
    with pytest.raises(ValueError, match="directory name"):
        Config.from_dict({"artifacts": {"slides": artifact(template="../evil", content="content.html")}})


def test_guideline_is_a_named_user_file(tmp_path: Path, monkeypatch) -> None:
    user_config = tmp_path / ".config" / "html-mcp-web"
    guideline = user_config / "guidelines" / "team-meeting" / "GUIDELINE.md"
    guideline.parent.mkdir(parents=True)
    guideline.write_text("# Team meeting\n", encoding="utf-8")
    monkeypatch.setattr(config_module, "USER_CONFIG_DIR", user_config)

    config = Config.from_dict({
        "artifacts": {"slides": artifact()},
        "guideline": "team-meeting",
    })
    assert get_guideline_files(config) == [guideline]
    assert config.to_dict()["guideline"] == "team-meeting"
    with pytest.raises(ValueError, match="directory name"):
        Config.from_dict({"artifacts": {"slides": artifact()}, "guideline": "../private"})


def test_a_user_guideline_overrides_the_built_in_one(tmp_path: Path, monkeypatch) -> None:
    user_config = tmp_path / ".config" / "html-mcp-web"
    monkeypatch.setattr(config_module, "USER_CONFIG_DIR", user_config)
    config = Config.from_dict({"artifacts": {"slides": artifact()}, "guideline": "neutral-slides"})
    built_in = Path(config_module.__file__).resolve().parent.parent / "guidelines" / "neutral-slides" / "GUIDELINE.md"
    assert get_guideline_files(config) == [built_in]
    assert built_in.is_file()
    own = user_config / "guidelines" / "neutral-slides" / "GUIDELINE.md"
    own.parent.mkdir(parents=True)
    own.write_text("# My neutral slides\n", encoding="utf-8")
    assert get_guideline_files(config) == [own]


def test_a_guideline_extends_another_and_is_read_after_it(tmp_path: Path, monkeypatch) -> None:
    user_config = tmp_path / ".config" / "html-mcp-web"
    monkeypatch.setattr(config_module, "USER_CONFIG_DIR", user_config)
    own = user_config / "guidelines" / "team-meeting" / "GUIDELINE.md"
    own.parent.mkdir(parents=True)
    own.write_text("---\nextends: neutral-slides\n---\n# Team meeting\n", encoding="utf-8")
    config = Config.from_dict({"artifacts": {"slides": artifact()}, "guideline": "team-meeting"})
    built_in = Path(config_module.__file__).resolve().parent.parent / "guidelines" / "neutral-slides" / "GUIDELINE.md"
    assert get_guideline_files(config) == [built_in, own]

    own.write_text("---\nextends: missing\n---\n", encoding="utf-8")
    path = tmp_path / ".html-mcp-web.yaml"
    path.write_text("artifacts:\n  slides:\n    layout: slides\n"
                    "    main: artifact.html\nguideline: team-meeting\n", encoding="utf-8")
    with pytest.raises(FileNotFoundError, match="missing"):
        load_config(path)
    own.write_text("---\nextends: team-meeting\n---\n", encoding="utf-8")
    with pytest.raises(ValueError, match="extends itself"):
        get_guideline_files(config)
    own.write_text("---\n- a list\n---\n", encoding="utf-8")
    with pytest.raises(ValueError, match="keys and values"):
        get_guideline_files(config)


def test_a_guideline_may_be_a_claude_skill(tmp_path: Path, monkeypatch) -> None:
    """A skill's SKILL.md, linked in as a guideline, opens with its name and description;
    those keys are left alone, and extends still names the one it adds to."""
    user_config = tmp_path / ".config" / "html-mcp-web"
    monkeypatch.setattr(config_module, "USER_CONFIG_DIR", user_config)
    skill = tmp_path / "skills" / "team-meeting"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: team-meeting\ndescription: Write meeting slides.\n"
                                    "extends: neutral-slides\n---\n# Team meeting\n", encoding="utf-8")
    own = user_config / "guidelines" / "team-meeting"
    own.mkdir(parents=True)
    (own / "GUIDELINE.md").symlink_to(skill / "SKILL.md")
    config = Config.from_dict({"artifacts": {"slides": artifact()}, "guideline": "team-meeting"})
    built_in = Path(config_module.__file__).resolve().parent.parent / "guidelines" / "neutral-slides" / "GUIDELINE.md"
    assert get_guideline_files(config) == [built_in, (skill / "SKILL.md").resolve()]


def test_load_config_rejects_a_missing_guideline(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(config_module, "USER_CONFIG_DIR", tmp_path / "user-config")
    path = tmp_path / ".html-mcp-web.yaml"
    path.write_text(
        "artifacts:\n  slides:\n    layout: slides\n    main: artifact.html\n"
        "guideline: missing\n",
        encoding="utf-8",
    )
    with pytest.raises(FileNotFoundError, match="configured guideline not found"):
        load_config(path)


def test_user_template_takes_priority_over_public_template(tmp_path: Path, monkeypatch) -> None:
    user_config = tmp_path / ".config" / "html-mcp-web"
    user_template = user_config / "templates" / "neutral-slides"
    user_template.mkdir(parents=True)
    monkeypatch.setattr(config_module, "USER_CONFIG_DIR", user_config)
    config = Config.from_dict({"artifacts": {
        "slides": artifact(template="neutral-slides", content="content.html"),
    }})

    assert get_template_dir(config, "slides") == user_template


def test_public_template_is_used_when_user_template_is_absent(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(config_module, "USER_CONFIG_DIR", tmp_path / ".config" / "html-mcp-web")
    config = Config.from_dict({"artifacts": {
        "slides": artifact(template="neutral-slides", content="content.html"),
    }})

    template = get_template_dir(config, "slides")
    assert template is not None
    assert template.name == "neutral-slides"
    assert template.parent.name == "templates"
    assert template.is_dir()


def test_an_artifact_follows_the_neutral_guideline_of_its_layout(tmp_path: Path, monkeypatch) -> None:
    """A guideline built on the neutral guideline of one layout is for that layout's
    documents, so a report in the same project follows neutral-report instead, while a
    guideline built on nothing neutral applies to every artifact."""
    from html_mcp_web.config import guideline_files_for

    user_config = tmp_path / ".config" / "html-mcp-web"
    monkeypatch.setattr(config_module, "USER_CONFIG_DIR", user_config)
    meeting = user_config / "guidelines" / "team-meeting" / "GUIDELINE.md"
    meeting.parent.mkdir(parents=True)
    meeting.write_text("---\nextends: neutral-slides\n---\n# Team meeting\n", encoding="utf-8")
    built_in = Path(config_module.__file__).resolve().parent.parent / "guidelines"
    config = Config.from_dict({"artifacts": {"slides": artifact()}, "guideline": "team-meeting"})
    assert guideline_files_for(config, "slides") == [built_in / "neutral-slides" / "GUIDELINE.md", meeting]
    assert guideline_files_for(config, "report") == [built_in / "neutral-report" / "GUIDELINE.md"]
    plain = user_config / "guidelines" / "plain" / "GUIDELINE.md"
    plain.parent.mkdir(parents=True)
    plain.write_text("# Plain\n", encoding="utf-8")
    config = Config.from_dict({"artifacts": {"slides": artifact()}, "guideline": "plain"})
    assert guideline_files_for(config, "report") == [plain]
    assert (built_in / "neutral-report" / "GUIDELINE.md").is_file()


@pytest.mark.parametrize("example", sorted(str(path.relative_to(Path(__file__).resolve().parent.parent))
                                            for path in (Path(__file__).resolve().parent.parent / "examples").rglob(".html-mcp-web.yaml")))
def test_the_example_configurations_load(example: str) -> None:
    """Each example a reader copies is a configuration the server takes as it is."""
    config = load_config(Path(__file__).resolve().parent.parent / example)
    assert config.artifacts


def test_the_update_check_is_on_unless_the_config_turns_it_off() -> None:
    assert Config.from_dict({"artifacts": {"slides": artifact()}}).update_check is True
    assert "update_check" not in Config.from_dict({"artifacts": {"slides": artifact()}}).to_dict()
    off = Config.from_dict({"artifacts": {"slides": artifact()}, "update_check": False})
    assert off.update_check is False and off.to_dict()["update_check"] is False
    with pytest.raises(ValueError, match="update_check must be true or false"):
        Config.from_dict({"artifacts": {"slides": artifact()}, "update_check": "no"})


def test_the_banned_words_are_checked_unless_the_config_turns_them_off() -> None:
    assert Config.from_dict({"artifacts": {"slides": artifact()}}).banned_words is True
    assert "banned_words" not in Config.from_dict({"artifacts": {"slides": artifact()}}).to_dict()
    off = Config.from_dict({"artifacts": {"slides": artifact()}, "banned_words": False})
    assert off.banned_words is False and off.to_dict()["banned_words"] is False
    with pytest.raises(ValueError, match="banned_words must be true or false"):
        Config.from_dict({"artifacts": {"slides": artifact()}, "banned_words": "no"})


def test_each_guideline_of_a_chain_brings_its_own_list_of_banned_words(tmp_path: Path, monkeypatch) -> None:
    """A list stands beside its guideline's GUIDELINE.md, also where that file is a link to a
    skill kept elsewhere. A guideline without one bans nothing, as every built-in one does,
    and one of another layout's is not followed, its list included."""
    from html_mcp_web.banned_words import read_lists
    from html_mcp_web.config import guideline_folders_for

    user_config = tmp_path / ".config" / "html-mcp-web"
    monkeypatch.setattr(config_module, "USER_CONFIG_DIR", user_config)
    built_in = Path(config_module.__file__).resolve().parent.parent / "guidelines"
    assert list(built_in.rglob("banned-words.yaml")) == []
    skill = tmp_path / "skills" / "bakery"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: bakery\nextends: kitchen\n---\n", encoding="utf-8")
    for name in ("bakery", "kitchen"):
        (user_config / "guidelines" / name).mkdir(parents=True)
    (user_config / "guidelines" / "bakery" / "GUIDELINE.md").symlink_to(skill / "SKILL.md")
    (user_config / "guidelines" / "kitchen" / "GUIDELINE.md").write_text("---\nextends: neutral-slides\n---\n", encoding="utf-8")
    bakery = user_config / "guidelines" / "bakery" / "banned-words.yaml"
    kitchen = user_config / "guidelines" / "kitchen" / "banned-words.yaml"
    config = Config.from_dict({"artifacts": {"slides": artifact()}, "guideline": "bakery"})
    assert read_lists(guideline_folders_for(config, "slides")) == []

    bakery.write_text("words:\n  - pattern: 부풀(린|려)\n    use: 발효\n  - pattern: yummy\n", encoding="utf-8")
    kitchen.write_text("scripts: true\nwords: []\n", encoding="utf-8")
    assert read_lists(guideline_folders_for(config, "slides")) == [
        {"guideline": "kitchen", "scripts": True, "words": []},
        {"guideline": "bakery", "scripts": False, "words": [{"pattern": "부풀(린|려)", "use": "발효"}, {"pattern": "yummy"}]},
    ]
    assert read_lists(guideline_folders_for(config, "report")) == []

    for text, said in (("- yummy\n", "the file holds words"), ("words: []\nword: []\n", "the file holds words"),
                       ("words: []\nscripts: some\n", "scripts must be true or false"),
                       ("words:\n  - pattern: 250\n", "entry 1 of words needs a pattern"),
                       ("words:\n  - use: dough\n", "entry 1 of words needs a pattern"),
                       ("words: [\n", "while parsing")):
        kitchen.write_text(text, encoding="utf-8")
        broken, whole = read_lists(guideline_folders_for(config, "slides"))
        assert broken["guideline"] == "kitchen" and broken["problem"].startswith(f"{kitchen}: ") and said in broken["problem"]
        assert whole["guideline"] == "bakery" and len(whole["words"]) == 2


def test_a_document_is_an_artifact_kind() -> None:
    config = Config.from_dict({"artifacts": {"memo": artifact("document", "memo.html")}})
    assert config.artifacts["memo"].layout == "document"


def test_a_document_follows_the_document_guideline_built_on_the_report_one(tmp_path, monkeypatch) -> None:
    from html_mcp_web.config import guideline_files_for
    user = tmp_path / ".config" / "html-mcp-web"
    monkeypatch.setattr(config_module, "USER_CONFIG_DIR", user)
    mine = user / "guidelines" / "neutral-document" / "GUIDELINE.md"
    mine.parent.mkdir(parents=True)
    mine.write_text("---\nextends: neutral-report\n---\n# Document\n", encoding="utf-8")
    built_in = Path(config_module.__file__).resolve().parent.parent / "guidelines"
    report = built_in / "neutral-report" / "GUIDELINE.md"
    for configured in ("neutral-report", "neutral-document", "neutral-slides"):
        config = Config.from_dict({"artifacts": {"memo": artifact("document")}, "guideline": configured})
        assert guideline_files_for(config, "document") == [report, mine]
    config = Config.from_dict({"artifacts": {"memo": artifact("document")}, "guideline": "neutral-document"})
    assert guideline_files_for(config, "report") == [report]
    assert guideline_files_for(config, "slides") == [built_in / "neutral-slides" / "GUIDELINE.md"]


def doc(**values) -> dict:
    return artifact("document", "deck/doc.html", template="neutral-document", content="deck/content.html", **values)


def test_a_received_file_belongs_to_a_document_with_a_template() -> None:
    ok = Config.from_dict({"artifacts": {"letter": doc(received="deck/received.docx")}})
    entry = ok.artifacts["letter"]
    assert entry.received == "deck/received.docx"
    assert list(entry.to_dict()) == ["layout", "main", "template", "content", "received"]
    assert Config.from_dict({"artifacts": {"letter": entry.to_dict()}}).artifacts["letter"] == entry
    assert Config.from_dict({"artifacts": {"letter": doc()}}).artifacts["letter"].received is None
    assert "received" not in Config.from_dict({"artifacts": {"letter": doc()}}).artifacts["letter"].to_dict()
    assert Config.from_dict({"artifacts": {"letter": doc(received="deck/r.hwpx")}}).artifacts["letter"].received

    with pytest.raises(ValueError, match="artifact 'x' received applies to document artifacts with a template"):
        Config.from_dict({"artifacts": {"x": artifact("report", "a/m.html", template="neutral-report",
                                                       content="a/c.html", received="a/r.docx")}})
    with pytest.raises(ValueError, match="artifact 'x' received applies to document artifacts with a template"):
        Config.from_dict({"artifacts": {"x": artifact("document", "a/m.html", received="a/r.docx")}})
    with pytest.raises(ValueError, match="artifact 'x' received must name a .docx, .hwpx or .pptx file"):
        Config.from_dict({"artifacts": {"x": {**doc(), "received": "deck/r.hwp"}}})
    with pytest.raises(ValueError, match="artifact 'x' received must sit in the content's folder"):
        Config.from_dict({"artifacts": {"x": {**doc(), "received": "other/r.docx"}}})


def test_add_artifact_creates_or_extends_the_config(tmp_path: Path) -> None:
    import yaml

    path = tmp_path / ".html-mcp-web.yaml"
    entry = doc(received="deck/received.docx")
    assert add_artifact(path, "letter", entry, port=9123) == path
    written = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert written["port"] == 9123
    assert written["artifacts"] == {"letter": entry}
    assert list(written["artifacts"]["letter"]) == ["layout", "main", "template", "content", "received"]

    # an existing config keeps its other artifacts and keys as written, without the defaults
    path.write_text(
        "guideline: neutral\nupdate_check: false\nignore: ['*.tmp']\nartifacts:\n  old:\n    layout: slides\n    main: old/s.html\n",
        encoding="utf-8")
    second = artifact("document", "two/doc.html", template="neutral-document", content="two/content.html",
                      received="two/received.hwpx")
    add_artifact(path, "second", second)
    written = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert written["guideline"] == "neutral" and written["update_check"] is False and written["ignore"] == ["*.tmp"]
    assert "port" not in written and "watch" not in written
    assert written["artifacts"] == {"old": {"layout": "slides", "main": "old/s.html"}, "second": second}

    before = path.read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="artifact 'old' already exists"):
        add_artifact(path, "old", artifact(main="x/s.html"))
    # a file of another artifact's folder is refused by the folder rule
    with pytest.raises(ValueError, match="received must sit in the content's folder"):
        add_artifact(path, "third", {**doc(), "main": "three/doc.html", "content": "three/content.html",
                                      "received": "two/received.docx"})
    with pytest.raises(ValueError, match="keep their files in one folder"):
        add_artifact(path, "fourth", artifact(main="two/other.html"))
    assert path.read_text(encoding="utf-8") == before


@pytest.mark.parametrize("alias", ["", ".", "..", "a/b", "a\\b", "a\x00b", "a\nb"])
def test_add_artifact_refuses_an_alias_that_cannot_name_a_folder(tmp_path: Path, alias: str) -> None:
    path = tmp_path / ".html-mcp-web.yaml"
    with pytest.raises(ValueError, match="cannot name an artifact"):
        add_artifact(path, alias, artifact(main="x/s.html"))
    assert not path.exists()


@pytest.mark.parametrize("main", ["doc.html", "../x/doc.html", "artifacts/../doc.html", "/abs/x/doc.html"])
def test_add_artifact_requires_the_folder_strictly_inside_the_project(tmp_path: Path, main: str) -> None:
    path = tmp_path / "project" / ".html-mcp-web.yaml"
    path.parent.mkdir()
    with pytest.raises(ValueError):
        add_artifact(path, "x", artifact(main=main))
    assert not path.exists()


OWNER = (
    "# my project\n"
    "guideline: neutral\n"
    "\n"
    "artifacts:\n"
    "    \ud55c\uad6d\uc5b4 \ubcf4\uace0\uc11c: {layout: slides, main: old/s.html}  # first\n"
    "    # kept\n"
    "    deck:\n"
    "        layout: slides\n"
    "        main: deck/s.html\n"
    "\n"
    "ignore: ['*.tmp']  # trailing\n"
)


def test_add_artifact_keeps_every_byte_of_the_owners_config(tmp_path: Path) -> None:
    path = tmp_path / ".html-mcp-web.yaml"
    path.write_bytes(OWNER.encode("utf-8"))
    entry = artifact("document", "deck2/doc.html", template="neutral-document", content="deck2/content.html",
                     received="deck2/received.docx")
    add_artifact(path, "\uc0c8 \ubb38\uc11c", entry)
    text = path.read_bytes().decode("utf-8")
    assert text.startswith(OWNER.split("\nignore:")[0])
    assert text.endswith("\nignore: ['*.tmp']  # trailing\n")
    assert "\uc0c8 \ubb38\uc11c:" in text and "\\u" not in text
    # nothing but the entry's lines was added, indented as the others are
    config = Config.from_dict(__import__("yaml").safe_load(text), config_path=path.resolve())
    assert list(config.artifacts) == ["\ud55c\uad6d\uc5b4 \ubcf4\uace0\uc11c", "deck", "\uc0c8 \ubb38\uc11c"]
    assert config.artifacts["\uc0c8 \ubb38\uc11c"].received == "deck2/received.docx"
    assert config.ignore == ["*.tmp"]
    lines_before = OWNER.splitlines(keepends=True)
    lines_after = text.splitlines(keepends=True)
    assert [l for l in lines_after if l in lines_before] == lines_before
    assert all(l.startswith("    ") for l in lines_after if l not in lines_before)


def test_add_artifact_keeps_crlf_and_falls_back_for_a_flow_artifacts_key(tmp_path: Path) -> None:
    import yaml

    path = tmp_path / ".html-mcp-web.yaml"
    path.write_bytes(b"artifacts:\r\n  a:\r\n    layout: slides\r\n    main: a/s.html\r\nport: 9000")
    add_artifact(path, "b", artifact(main="b/s.html"))
    data = path.read_bytes()
    assert data.startswith(b"artifacts:\r\n  a:\r\n    layout: slides\r\n    main: a/s.html\r\n  b:\r\n")
    assert data.endswith(b"port: 9000") and data.count(b"\n") == data.count(b"\r\n")
    assert yaml.safe_load(data)["artifacts"]["b"] == artifact(main="b/s.html")

    flow = tmp_path / "f" / ".html-mcp-web.yaml"
    flow.parent.mkdir()
    flow.write_text("artifacts: {a: {layout: slides, main: a/s.html}}\n", encoding="utf-8")
    add_artifact(flow, "\ud55c", artifact(main="b/s.html"))
    assert "\ud55c:" in flow.read_text(encoding="utf-8")
    assert list(yaml.safe_load(flow.read_text(encoding="utf-8"))["artifacts"]) == ["a", "\ud55c"]


def test_add_artifact_keeps_the_mode_and_writes_through_a_symlink(tmp_path: Path) -> None:
    import os

    real = tmp_path / "real.yaml"
    real.write_text("artifacts:\n  a:\n    layout: slides\n    main: a/s.html\n", encoding="utf-8")
    real.chmod(0o600)
    link = tmp_path / ".html-mcp-web.yaml"
    link.symlink_to(real)
    add_artifact(link, "b", artifact(main="b/s.html"))
    assert link.is_symlink() and "b:" in real.read_text(encoding="utf-8")
    # Windows keeps no mode but read-only, which a file being written cannot have.
    if os.name != "nt":
        assert os.stat(real).st_mode & 0o777 == 0o600


def test_add_artifact_turns_a_broken_yaml_into_a_value_error(tmp_path: Path) -> None:
    path = tmp_path / ".html-mcp-web.yaml"
    path.write_text("artifacts: [unclosed\n", encoding="utf-8")
    with pytest.raises(ValueError):
        add_artifact(path, "b", artifact(main="b/s.html"))


@pytest.mark.parametrize("main", ["three/../two/doc.html", "artifacts/doc.html", "Two/doc.html", "two/./x.html"])
def test_add_artifact_refuses_a_folder_that_is_another_artifacts_or_the_artifacts_folder(
        tmp_path: Path, main: str) -> None:
    path = tmp_path / ".html-mcp-web.yaml"
    add_artifact(path, "second", artifact(main="two/doc.html"))
    before = path.read_bytes()
    with pytest.raises(ValueError):
        add_artifact(path, "third", artifact(main=main))
    assert path.read_bytes() == before


def test_add_artifact_refuses_to_drop_the_owners_comments(tmp_path: Path) -> None:
    """A config whose artifacts cannot take a new entry line by line (flow style, a quoted key)
    is written whole only when it holds no comment; one with comments is refused, saying how to
    write it, and left as it was. Mutation caught: the comments dropped silently."""
    path = tmp_path / ".html-mcp-web.yaml"
    owner = "# the owner's notes\nartifacts: {a: {layout: slides, main: a/s.html}}\nport: 9000  # kept\n"
    path.write_text(owner, encoding="utf-8")
    with pytest.raises(ValueError, match="comments.*block style"):
        add_artifact(path, "b", artifact(main="b/s.html"))
    assert path.read_text(encoding="utf-8") == owner


def test_add_artifact_writes_after_the_last_entrys_own_comments(tmp_path: Path) -> None:
    """A comment indented under the last entry stays with it, above the new entry, and a comment
    at the margin before the next key stays with that key. Mutation caught: the new entry
    written between the last entry and its comment."""
    path = tmp_path / ".html-mcp-web.yaml"
    path.write_text("artifacts:\n  a:\n    layout: slides\n    main: a/s.html\n    # a's tail\n"
                    "# the port\nport: 9000\n", encoding="utf-8")
    add_artifact(path, "b", artifact(main="b/s.html"))
    text = path.read_text(encoding="utf-8")
    assert text.startswith("artifacts:\n  a:\n    layout: slides\n    main: a/s.html\n    # a's tail\n  b:\n")
    assert text.endswith("# the port\nport: 9000\n")


def test_frame_hosts_names_origins_and_is_none_by_default(tmp_path: Path) -> None:
    """Only a host on this machine is told which artifact the page shows, unless frame_hosts
    names its origin: a scheme, a host and an optional port, with no path."""
    base = {"artifacts": {"a": {"layout": "document", "main": "a/main.html"}}}
    assert Config.from_dict(base).frame_hosts == []
    assert "frame_hosts" not in Config.from_dict(base).to_dict()
    named = Config.from_dict({**base, "frame_hosts": ["https://Tool.Example.org", "http://box.lan:8765"]})
    assert named.frame_hosts == ["https://tool.example.org", "http://box.lan:8765"]
    assert named.to_dict()["frame_hosts"] == named.frame_hosts
    for wrong in ("tool.example.org", "https://tool.example.org/page", "*", "ftp://x.org"):
        with pytest.raises(ValueError, match="frame_hosts"):
            Config.from_dict({**base, "frame_hosts": [wrong]})
    # A browser writes no default port and no trailing dot in an origin, so such an entry would
    # never match: it is refused with what to write.
    for wrong, said in (("https://tool.example.org:443", "'https://tool.example.org'"), ("http://box:80", "'http://box'"),
                        ("https://tool.example.org.", "dot"), ("http://box.lan.:8765", "dot")):
        with pytest.raises(ValueError, match=said):
            Config.from_dict({**base, "frame_hosts": [wrong]})
    assert Config.from_dict({**base, "frame_hosts": ["http://box:8443", "https://box:80"]}).frame_hosts == [
        "http://box:8443", "https://box:80"]


def test_a_paper_may_be_written_by_its_kind() -> None:
    """The README and the command line call the two-column layout a paper: a config that says
    paper loads, as report, the key existing configs keep."""
    config = Config.from_dict({"artifacts": {"a": {"layout": "paper", "main": "a/main.html"}}})
    assert config.artifacts["a"].layout == "report"
    with pytest.raises(ValueError, match="document, slides or paper"):
        Config.from_dict({"artifacts": {"a": {"layout": "poster", "main": "a/main.html"}}})


def test_korean_nfd_on_disk_matches_nfc_config_without_renaming(tmp_path: Path) -> None:
    """A Korean folder or file copied from macOS sits on disk in NFD while .html-mcp-web.yaml
    spells it in NFC: lookups match in NFC and still open the real NFD path without renaming."""
    import os
    import unicodedata
    import yaml

    from html_mcp_web.config import get_content_file

    nfc_alias = unicodedata.normalize("NFC", "보고서")
    nfd_alias = unicodedata.normalize("NFD", "보고서")
    nfc_main = unicodedata.normalize("NFC", "본문.html")
    nfd_main = unicodedata.normalize("NFD", "본문.html")
    nfc_content = unicodedata.normalize("NFC", "초안.html")
    nfd_content = unicodedata.normalize("NFD", "초안.html")

    real_dir = tmp_path / "artifacts" / nfd_alias
    real_dir.mkdir(parents=True)
    real_main = real_dir / nfd_main
    real_content = real_dir / nfd_content
    real_main.write_text("<p>built</p>", encoding="utf-8")
    real_content.write_text("<section>draft</section>", encoding="utf-8")

    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({
        "artifacts": {
            nfc_alias: {
                "layout": "slides",
                "main": f"artifacts/{nfc_alias}/{nfc_main}",
                "template": "neutral-slides",
                "content": f"artifacts/{nfc_alias}/{nfc_content}",
            },
        },
    }, sort_keys=False, allow_unicode=True), encoding="utf-8")

    config = load_config(config_path)
    assert get_main_file(config, nfc_alias) == real_main
    assert get_main_file(config, nfd_alias) == real_main
    assert get_content_file(config, nfc_alias) == real_content
    assert get_content_file(config, nfd_alias) == real_content
    for name in (
        nfc_alias,
        nfd_alias,
        f"artifacts/{nfc_alias}/{nfc_main}",
        f"artifacts/{nfd_alias}/{nfd_main}",
        f"artifacts/{nfc_alias}/{nfc_content}",
        f"artifacts/{nfd_alias}/{nfd_content}",
        str(tmp_path / "artifacts" / nfc_alias / nfc_main),
        str(real_main),
    ):
        assert find_alias(config, name) == nfc_alias, name
    # The user's NFD folder and file names on disk are untouched.
    assert os.listdir(tmp_path / "artifacts") == [nfd_alias]
    assert sorted(os.listdir(real_dir)) == sorted([nfd_main, nfd_content])


def test_normalization_duplicates_are_refused_in_config_and_on_disk(tmp_path: Path) -> None:
    """Two aliases, folders, or on-disk entries that differ only in Unicode normalisation are
    refused as duplicates rather than mixed up."""
    import os
    import unicodedata

    nfc = unicodedata.normalize("NFC", "보고서")
    nfd = unicodedata.normalize("NFD", "보고서")
    nfc_file = unicodedata.normalize("NFC", "본문.html")
    nfd_file = unicodedata.normalize("NFD", "본문.html")

    with pytest.raises(ValueError, match="normalis|duplicate"):
        Config.from_dict({"artifacts": {
            nfc: artifact(main="a/slides.html"),
            nfd: artifact(main="b/slides.html"),
        }})
    with pytest.raises(ValueError, match="unique"):
        Config.from_dict({"artifacts": {
            "first": artifact(main=f"{nfc}/{nfc_file}"),
            "second": artifact(main=f"{nfd}/{nfd_file}"),
        }})
    with pytest.raises(ValueError, match="one folder"):
        Config.from_dict({"artifacts": {
            "first": artifact(main=f"artifacts/{nfc}/first.html"),
            "second": artifact(main=f"artifacts/{nfd}/second.html"),
        }})
    with pytest.raises(ValueError, match="differ"):
        Config.from_dict({"artifacts": {
            "only": artifact(main=f"artifacts/{nfc}/{nfc_file}",
                             template="neutral-slides",
                             content=f"artifacts/{nfd}/{nfd_file}"),
        }})

    config_path = tmp_path / "add" / ".html-mcp-web.yaml"
    add_artifact(config_path, nfc, artifact(main=f"artifacts/{nfc}/slides.html"))
    with pytest.raises(ValueError, match="already exists"):
        add_artifact(config_path, nfd, artifact(main="artifacts/other/slides.html"))
    with pytest.raises(ValueError, match="one folder"):
        add_artifact(config_path, "other", artifact(main=f"artifacts/{nfd}/other.html"))

    # Two folders on disk differing only in normalisation.
    dup_folders = tmp_path / "dup-folders"
    (dup_folders / "artifacts" / nfc).mkdir(parents=True)
    (dup_folders / "artifacts" / nfd).mkdir(parents=True, exist_ok=True)
    if len(os.listdir(dup_folders / "artifacts")) == 2:
        (dup_folders / "artifacts" / nfc / "slides.html").write_text("<p>nfc</p>", encoding="utf-8")
        (dup_folders / "artifacts" / nfd / "slides.html").write_text("<p>nfd</p>", encoding="utf-8")
        with pytest.raises(ValueError, match="normalis|duplicate"):
            Config.from_dict({"artifacts": {nfc: artifact(main=f"artifacts/{nfc}/slides.html")}},
                             config_path=dup_folders / ".html-mcp-web.yaml")

    # Two files in one folder differing only in normalisation.
    dup_files = tmp_path / "dup-files"
    folder = dup_files / "artifacts" / nfd
    folder.mkdir(parents=True)
    (folder / nfc_file).write_text("<p>nfc</p>", encoding="utf-8")
    (folder / nfd_file).write_text("<p>nfd</p>", encoding="utf-8")
    if len(os.listdir(folder)) == 2:
        with pytest.raises(ValueError, match="normalis|duplicate"):
            Config.from_dict({"artifacts": {nfc: artifact(main=f"artifacts/{nfc}/{nfc_file}")}},
                             config_path=dup_files / ".html-mcp-web.yaml")


def test_a_made_files_page_is_built_by_a_document_template(tmp_path: Path, monkeypatch) -> None:
    """Catches: a document's file read in the plain template's faces when its page had its own template; a
    deck's file given to a slides template, which cannot build it."""
    from html_mcp_web.config import get_builder_dir

    monkeypatch.setattr(config_module, "USER_CONFIG_DIR", tmp_path)
    own = tmp_path / "templates" / "own-memo"
    own.mkdir(parents=True)
    (own / "build.py").write_text("from html_mcp_web.document import build\n", encoding="utf-8")
    config = Config.from_dict({"artifacts": {
        "Memo": {"layout": "document", "main": "memo/page.html", "content": "memo/content.html", "template": "own-memo",
                 "file": "memo/file-docx/document.docx"},
        "Talk": {"layout": "slides", "main": "talk/page.html", "content": "talk/content.html",
                 "template": "neutral-slides", "file": "talk/file-pptx/document.pptx"},
    }})
    assert get_builder_dir(config, "Memo") == own
    assert get_builder_dir(config, "Talk").name == "neutral-document"
