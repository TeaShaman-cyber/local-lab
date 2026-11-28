import pytest
from report import read_lcov, score


def test_branch_first():
    cov = read_lcov("SF:a.py\nDA:1,1\nBRDA:1,0,0,1\nBRDA:1,0,1,-\nend_of_record\n")
    assert score(4, 1, 1, cov["a.py"]) == (1, 2, "branch", 6.0)


def test_missing_is_not_measured_zero():
    cov = read_lcov("SF:a.py\nDA:4,0\nDA:5,0\nend_of_record\n")
    assert score(5, 4, 5, cov["a.py"]) == (0, 2, "line", 30.0)
    assert score(5, 1, 3, cov["a.py"]) == (0, 0, "unknown", None)
    assert score(5, 1, 3, None) == (0, 0, "unknown", None)


@pytest.mark.parametrize("raw", [
    "SF:a.py\nDA:1,1\nDA:1,0\nend_of_record\n",
    "SF:a.py\nend_of_record\nSF:a.py\nend_of_record\n",
    "SF:/a.py\nend_of_record\n",
    "SF:../a.py\nend_of_record\n",
    "DA:1,1\n",
])
def test_invalid_lcov_rejected(raw):
    with pytest.raises(ValueError):
        read_lcov(raw)


def test_windows_path_matches_git_path():
    cov = read_lcov("SF:tools\\thinkpad_fan\\a.py\nDA:1,1\nend_of_record\n")
    assert list(cov) == ["tools/thinkpad_fan/a.py"]


@pytest.mark.parametrize("raw", [
    "SF:C:\\a.py\nend_of_record\n",
    "SF:..\\a.py\nend_of_record\n",
    "SF:a\\b.py\nend_of_record\nSF:a/b.py\nend_of_record\n",
])
def test_normalized_path_is_relative_and_unique(raw):
    with pytest.raises(ValueError):
        read_lcov(raw)
