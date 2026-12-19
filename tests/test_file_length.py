import json

import pytest
from support import APPROVED_ENV, BASELINE_PATH, TODAY_ENV, commit_all, git, init_repo, run, run_metrics, write

from trust_checks import config, metrics
from trust_checks.config import ConfigError, parse

BASE_TOML = (
    '[metrics.file_length]\nroots = ["src", "scripts"]\nextensions = [".py", ".sh"]\nexclude = []\nlimit = 800\n'
)


def make_lines(count: int, trailing_newline: bool = True) -> str:
    body = "\n".join(f"line_{index} = {index}" for index in range(1, count + 1))
    return f"{body}\n" if trailing_newline and count > 0 else body


def file_length_repo(root, toml: str = BASE_TOML):
    init_repo(root)
    write(root, "trust.toml", toml)
    write(root, "src/ok.py", make_lines(10))
    write(root, "scripts/ok.sh", "echo ok\n")
    return root


class TestFileLengthBoundary:
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("", 0),
            ("a", 1),
            ("a\n", 1),
            ("a\nb", 2),
            ("a\nb\n", 2),
            ("a\r\nb\r\n", 2),
            (make_lines(800, trailing_newline=True), 800),
            (make_lines(800, trailing_newline=False), 800),
            (make_lines(801, trailing_newline=True), 801),
            (make_lines(801, trailing_newline=False), 801),
        ],
    )
    def test_count_lines(self, text, expected):
        assert metrics.count_lines(text) == expected

    def test_empty_file_not_counted_even_with_limit_one(self, tmp_path):
        toml = '[metrics.file_length]\nroots = ["src"]\nextensions = [".py"]\nlimit = 1\n'
        root = file_length_repo(tmp_path / "empty", toml)
        write(root, "src/empty.py", "")
        write(root, "src/ok.py", "a = 1\n")
        cfg = config.load(root / "trust.toml", "trust.toml", "trust.toml")
        values, problems = metrics.collect(root, cfg)
        assert problems == []
        assert values["long_files"] == 0
        assert values["long_files_excess_lines"] == 0

    @pytest.mark.parametrize("trailing", [True, False])
    def test_boundary_800_and_801(self, tmp_path, trailing):
        root = file_length_repo(tmp_path / f"bound_{trailing}")
        write(root, "src/exact.py", make_lines(800, trailing_newline=trailing))
        cfg = config.load(root / "trust.toml", "trust.toml", "trust.toml")
        values, problems = metrics.collect(root, cfg)
        assert problems == []
        assert values["long_files"] == 0
        assert values["long_files_excess_lines"] == 0

        write(root, "src/over.py", make_lines(801, trailing_newline=trailing))
        values, problems = metrics.collect(root, cfg)
        assert problems == []
        assert values["long_files"] == 1
        assert values["long_files_excess_lines"] == 1


class TestFileLengthCheck:
    def test_new_801_line_file_fails_with_problem_line(self, tmp_path, capsys):
        root = file_length_repo(tmp_path / "new_over")
        assert run_metrics(root, "--update") == 0
        baseline = json.loads((root / BASELINE_PATH).read_text(encoding="utf-8"))
        assert baseline["long_files"] == 0
        assert baseline["long_files_excess_lines"] == 0
        commit_all(root, "base")
        capsys.readouterr()

        write(root, "src/over.py", make_lines(801))
        assert run_metrics(root, "--check", "--base", "HEAD") == 1
        out = capsys.readouterr().out
        assert "long_files=1 (기준선 0)" in out
        assert "long_files_excess_lines=1 (기준선 0)" in out
        assert "src/over.py:1: 801줄(한도 800) — 파일을 기능별로 나눈다" in out
        assert out.splitlines()[-1].startswith("metrics: 문제 ")

        assert run_metrics(root, "--check", "--base", "HEAD", env=APPROVED_ENV) == 0
        capsys.readouterr()

    def test_only_excess_lines_increase_fails_and_reports_only_worsened_file(self, tmp_path, capsys):
        root = file_length_repo(tmp_path / "excess_only")
        write(root, "src/over.py", make_lines(801))
        write(root, "src/steady.py", make_lines(810))
        assert run_metrics(root, "--update") == 0
        baseline = json.loads((root / BASELINE_PATH).read_text(encoding="utf-8"))
        assert baseline["long_files"] == 2
        assert baseline["long_files_excess_lines"] == 11
        commit_all(root, "base")
        capsys.readouterr()

        write(root, "src/over.py", make_lines(802))
        assert run_metrics(root, "--check", "--base", "HEAD") == 1
        out = capsys.readouterr().out
        assert "long_files=2 (기준선 2)" in out
        assert "long_files_excess_lines=12 (기준선 11)" in out
        assert "long_files_excess_lines 가 기준선 11 보다 늘었다(현재 12)" in out
        assert "src/over.py:1: 802줄(한도 800) — 파일을 기능별로 나눈다" in out
        assert "src/steady.py:" not in out

    def test_decrease_prints_notice_and_passes(self, tmp_path, capsys):
        root = file_length_repo(tmp_path / "shrink")
        write(root, "src/over.py", make_lines(805))
        assert run_metrics(root, "--update") == 0
        commit_all(root, "base")
        capsys.readouterr()

        write(root, "src/over.py", make_lines(790))
        assert run_metrics(root, "--check", "--base", "HEAD") == 0
        out = capsys.readouterr().out
        assert "알림: long_files 가 기준선 1 보다 줄었다(현재 0)" in out
        assert "알림: long_files_excess_lines 가 기준선 5 보다 줄었다(현재 0)" in out


class TestFileLengthFiltering:
    def test_exclude_extensions_roots_and_gitignore(self, tmp_path):
        toml = (
            "[metrics.file_length]\n"
            'roots = ["src", "scripts"]\n'
            'extensions = [".py", ".sh", ".sql"]\n'
            'exclude = ["src/generated", "src/gen_*.py", "**/vendor/**"]\n'
            "limit = 800\n"
        )
        root = file_length_repo(tmp_path / "filter", toml)
        write(root, ".gitignore", "src/ignored.py\n")
        write(root, "src/generated/big.py", make_lines(900))
        write(root, "src/gen_auto.py", make_lines(900))
        write(root, "src/sub/vendor/big.py", make_lines(900))
        write(root, "src/notes.md", make_lines(900))
        write(root, "other/big.py", make_lines(900))
        write(root, "src/ignored.py", make_lines(900))
        commit_all(root, "base")
        cfg = config.load(root / "trust.toml", "trust.toml", "trust.toml")
        values, problems = metrics.collect(root, cfg)
        assert problems == []
        assert values["long_files"] == 0
        assert values["long_files_excess_lines"] == 0

        write(root, "scripts/big.sh", make_lines(803))
        write(root, "src/query.sql", make_lines(802))
        values, problems = metrics.collect(root, cfg)
        assert problems == []
        assert values["long_files"] == 2
        assert values["long_files_excess_lines"] == 5


class TestFileLengthKeyOverride:
    def test_key_override_sets_excess_key(self, tmp_path, capsys):
        toml = BASE_TOML + 'key = "big_modules"\n'
        root = file_length_repo(tmp_path / "key_override", toml)
        cfg = config.load(root / "trust.toml", "trust.toml", "trust.toml")
        keys = cfg.metric_keys()
        assert "big_modules" in keys
        assert "big_modules_excess_lines" in keys
        assert "long_files" not in keys
        assert "long_files_excess_lines" not in keys
        assert cfg.section_of("big_modules_excess_lines") == "file_length"

        write(root, "src/big.py", make_lines(804))
        assert run_metrics(root, "--update") == 0
        baseline = json.loads((root / BASELINE_PATH).read_text(encoding="utf-8"))
        assert baseline["big_modules"] == 1
        assert baseline["big_modules_excess_lines"] == 4
        commit_all(root, "base")
        capsys.readouterr()

        assert run_metrics(root, "--check", "--base", "HEAD") == 0
        out = capsys.readouterr().out
        assert "big_modules=1 (기준선 1)" in out
        assert "big_modules_excess_lines=4 (기준선 4)" in out

    def test_excess_key_collision_fails(self):
        text = (
            '[metrics.file_length]\nkey = "foo"\nroots = ["src"]\nextensions = [".py"]\nlimit = 10\n'
            '\n[metrics.knip]\nkey = "foo_excess_lines"\ndir = "web"\n'
        )
        with pytest.raises(ConfigError) as error:
            parse(text, "trust.toml")
        assert "foo_excess_lines" in str(error.value)
        assert "겹친다" in str(error.value)


class TestFileLengthValidation:
    @pytest.mark.parametrize(
        ("text", "needle"),
        [
            ('[metrics.file_length]\nextensions = [".py"]\nlimit = 800\n', "roots"),
            ('[metrics.file_length]\nroots = ["src"]\nlimit = 800\n', "extensions"),
            ('[metrics.file_length]\nroots = ["src"]\nextensions = [".py"]\n', "limit"),
            (BASE_TOML + "extra = 1\n", "모르는 열쇠 'extra'"),
            (BASE_TOML.replace('roots = ["src", "scripts"]', "roots = []"), "roots 이 비었다"),
            (BASE_TOML.replace('extensions = [".py", ".sh"]', "extensions = []"), "extensions 이 비었다"),
            (BASE_TOML.replace('extensions = [".py", ".sh"]', 'extensions = ["py"]'), "'.' 으로 시작"),
            (BASE_TOML.replace('extensions = [".py", ".sh"]', 'extensions = ["."]'), "'.' 으로 시작"),
            (BASE_TOML.replace("limit = 800", "limit = 0"), "1 이상 정수"),
            (BASE_TOML.replace("limit = 800", "limit = -5"), "1 이상 정수"),
            (BASE_TOML.replace("limit = 800", "limit = true"), "1 이상 정수"),
            (BASE_TOML.replace("limit = 800", 'limit = "800"'), "1 이상 정수"),
            (BASE_TOML.replace('"src"', '"/abs/src"'), "절대 경로"),
            (BASE_TOML.replace('"src"', '"../src"'), "'..'"),
        ],
    )
    def test_invalid_config_fails_with_fix_hint(self, text, needle):
        with pytest.raises(ConfigError) as error:
            parse(text, "trust.toml")
        message = str(error.value)
        assert needle in message
        assert " — " in message

    def test_missing_root_fails_even_with_label(self, tmp_path, capsys):
        root = file_length_repo(tmp_path / "missing_root")
        assert run_metrics(root, "--update") == 0
        commit_all(root, "base")
        capsys.readouterr()

        git(root, "rm", "-q", "-r", "scripts")
        for env in (TODAY_ENV, APPROVED_ENV):
            assert run_metrics(root, "--check", "--base", "HEAD", env=env) == 1
            out = capsys.readouterr().out
            assert "[metrics.file_length] 의 roots 'scripts'" in out
            assert "long_files=읽지 못함" in out
            assert "long_files_excess_lines=읽지 못함" in out
        assert run(root, "metrics") == 1
        assert "[metrics.file_length] 의 roots 'scripts'" in capsys.readouterr().out

    def test_symlink_root_fails_even_with_label(self, tmp_path, capsys):
        toml = '[metrics.file_length]\nroots = ["src"]\nextensions = [".py"]\nexclude = []\nlimit = 800\n'
        root = init_repo(tmp_path / "symlink_root")
        write(root, "trust.toml", toml)
        write(root, "lib/new.py", make_lines(801))
        (root / "src").symlink_to("lib")
        values = {**dict.fromkeys(config.COMMENT_KEYS, 0), "long_files": 0, "long_files_excess_lines": 0}
        write(root, BASELINE_PATH, metrics.render_baseline(values))
        commit_all(root, "base")
        capsys.readouterr()

        for env in (TODAY_ENV, APPROVED_ENV):
            assert run_metrics(root, "--check", "--base", "HEAD", env=env) == 1
            out = capsys.readouterr().out
            assert "[metrics.file_length] 의 roots 'src'" in out
            assert "원천을 확인할 수 없다" in out
            assert "roots 에는 링크가 아닌 실제 폴더를 적는다" in out
            assert "long_files=읽지 못함" in out
            assert "long_files_excess_lines=읽지 못함" in out
        assert run(root, "metrics") == 1
        assert "roots 에는 링크가 아닌 실제 폴더를 적는다" in capsys.readouterr().out

    def test_symlink_parent_of_root_fails_even_with_label(self, tmp_path, capsys):
        toml = '[metrics.file_length]\nroots = ["a/src"]\nextensions = [".py"]\nexclude = []\nlimit = 800\n'
        root = init_repo(tmp_path / "symlink_parent")
        write(root, "trust.toml", toml)
        write(root, "real_a/src/new.py", make_lines(801))
        (root / "a").symlink_to("real_a")
        values = {**dict.fromkeys(config.COMMENT_KEYS, 0), "long_files": 0, "long_files_excess_lines": 0}
        write(root, BASELINE_PATH, metrics.render_baseline(values))
        commit_all(root, "base")
        capsys.readouterr()

        for env in (TODAY_ENV, APPROVED_ENV):
            assert run_metrics(root, "--check", "--base", "HEAD", env=env) == 1
            out = capsys.readouterr().out
            assert "roots 에는 링크가 아닌 실제 폴더를 적는다" in out
            assert "long_files=읽지 못함" in out
            assert "long_files_excess_lines=읽지 못함" in out

    @pytest.mark.parametrize("missing_key", ["long_files", "long_files_excess_lines"])
    def test_missing_one_baseline_key_fails(self, tmp_path, capsys, missing_key):
        root = file_length_repo(tmp_path / f"missing_{missing_key}")
        assert run_metrics(root, "--update") == 0
        commit_all(root, "base")
        capsys.readouterr()

        data = json.loads((root / BASELINE_PATH).read_text(encoding="utf-8"))
        del data[missing_key]
        write(root, BASELINE_PATH, metrics.render_baseline(data))
        for env in (TODAY_ENV, APPROVED_ENV):
            assert run_metrics(root, "--check", "--base", "HEAD", env=env) == 1
            out = capsys.readouterr().out
            assert f"기준선에 열쇠 {missing_key} 가 없다" in out


class TestFileLengthConfigLoosening:
    def test_raising_limit_needs_label(self, tmp_path, capsys):
        root = file_length_repo(tmp_path / "raise_limit")
        assert run_metrics(root, "--update") == 0
        commit_all(root, "base")
        capsys.readouterr()

        write(root, "trust.toml", BASE_TOML.replace("limit = 800", "limit = 900"))
        assert run_metrics(root, "--check", "--base", "HEAD") == 1
        out = capsys.readouterr().out
        assert "[metrics.file_length] 설정이 기준 ref 와 다르다" in out
        assert "baseline-approved" in out

        assert run_metrics(root, "--check", "--base", "HEAD", env=APPROVED_ENV) == 0
        capsys.readouterr()

    @pytest.mark.parametrize(
        ("old", "new"),
        [
            ('roots = ["src", "scripts"]', 'roots = ["src"]'),
            ('extensions = [".py", ".sh"]', 'extensions = [".py"]'),
            ("exclude = []", 'exclude = ["src/ok.py"]'),
        ],
    )
    def test_changing_section_fields_needs_label(self, tmp_path, capsys, old, new):
        root = file_length_repo(tmp_path / "change_field")
        assert run_metrics(root, "--update") == 0
        commit_all(root, "base")
        capsys.readouterr()

        write(root, "trust.toml", BASE_TOML.replace(old, new))
        assert run_metrics(root, "--check", "--base", "HEAD") == 1
        out = capsys.readouterr().out
        assert "[metrics.file_length] 설정이 기준 ref 와 다르다" in out
        assert "baseline-approved" in out

        assert run_metrics(root, "--check", "--base", "HEAD", env=APPROVED_ENV) == 0
        capsys.readouterr()

    def test_changing_key_needs_label(self, tmp_path, capsys):
        root = file_length_repo(tmp_path / "change_key")
        assert run_metrics(root, "--update") == 0
        commit_all(root, "base")
        capsys.readouterr()

        write(root, "trust.toml", BASE_TOML + 'key = "big_files"\n')
        values = {**dict.fromkeys(config.COMMENT_KEYS, 0), "big_files": 0, "big_files_excess_lines": 0}
        write(root, BASELINE_PATH, metrics.render_baseline(values))
        assert run_metrics(root, "--check", "--base", "HEAD") == 1
        out = capsys.readouterr().out
        assert "[metrics.file_length] 의 열쇠 이름(key)을 'long_files' 에서 'big_files' 로 바꿨다" in out
        assert "long_files 가 지금 꺼져 있다" in out
        assert "long_files_excess_lines 가 지금 꺼져 있다" in out

        assert run_metrics(root, "--check", "--base", "HEAD", env=APPROVED_ENV) == 0
        capsys.readouterr()

    def test_removing_section_needs_label(self, tmp_path, capsys):
        root = file_length_repo(tmp_path / "remove_section")
        assert run_metrics(root, "--update") == 0
        commit_all(root, "base")
        capsys.readouterr()

        write(root, "trust.toml", "")
        values = dict.fromkeys(config.COMMENT_KEYS, 0)
        write(root, BASELINE_PATH, metrics.render_baseline(values))
        assert run_metrics(root, "--check", "--base", "HEAD") == 1
        out = capsys.readouterr().out
        assert "[metrics.file_length] 절을 지워 지표를 껐다" in out

        assert run_metrics(root, "--check", "--base", "HEAD", env=APPROVED_ENV) == 0
        capsys.readouterr()

    def test_newly_enabled_section_compares_with_worktree_and_notifies(self, tmp_path, capsys):
        root = init_repo(tmp_path / "newly_enabled")
        write(root, "trust.toml", "")
        write(root, "src/ok.py", make_lines(10))
        write(root, "scripts/ok.sh", "echo ok\n")
        assert run_metrics(root, "--update") == 0
        commit_all(root, "base")
        capsys.readouterr()

        write(root, "trust.toml", BASE_TOML)
        values = {**dict.fromkeys(config.COMMENT_KEYS, 0), "long_files": 0, "long_files_excess_lines": 0}
        write(root, BASELINE_PATH, metrics.render_baseline(values))
        assert run_metrics(root, "--check", "--base", "HEAD") == 0
        out = capsys.readouterr().out
        assert "알림: 기준 ref 기준선에 long_files 가 없다" in out
        assert "알림: 기준 ref 기준선에 long_files_excess_lines 가 없다" in out
