"""Tests for CVApplicator — applies CVReplacement items with safety checks."""
from __future__ import annotations

import shutil
import subprocess

import pytest

from backend.latex.applicator import CVApplicator, _locate
from backend.latex.compiler import LaTeXCompiler
from backend.llm.validators import CVReplacement

SAMPLE_CV = r"""\begin{rSection}{Profile}
Junior Food Scientist with laboratory experience in fish cell lines.
\end{rSection}
\begin{rSection}{Additional Information}
Skills & Cell culture techniques, XTT assays, HACCP, GMP
\end{rSection}
"""


def _make_replacement(**kwargs) -> CVReplacement:
    defaults = dict(
        section="Profile",
        original_text="Junior Food Scientist with laboratory experience in fish cell lines.",
        replacement_text="Junior Food Scientist with laboratory experience in fish cell lines, motivated to develop ISO 22000 expertise.",
        reason="Addresses ISO 22000 gap",
        job_requirement_matched="ISO 22000",
        confidence=0.85,
    )
    defaults.update(kwargs)
    return CVReplacement(**defaults)


def test_applicator_applies_valid_replacement():
    applicator = CVApplicator()
    replacement = _make_replacement()
    result_tex, applied = applicator.apply(SAMPLE_CV, [replacement])
    assert replacement.replacement_text in result_tex
    assert len(applied) == 1


def test_applicator_rejects_low_confidence():
    applicator = CVApplicator()
    replacement = _make_replacement(confidence=0.5)
    result_tex, applied = applicator.apply(SAMPLE_CV, [replacement])
    assert result_tex == SAMPLE_CV
    assert len(applied) == 0


def test_applicator_rejects_missing_original():
    """Replacement whose original_text is not in the CV is skipped."""
    applicator = CVApplicator()
    replacement = _make_replacement(original_text="This text does not exist in the CV at all.")
    result_tex, applied = applicator.apply(SAMPLE_CV, [replacement])
    assert result_tex == SAMPLE_CV
    assert len(applied) == 0


def test_applicator_rejects_new_latex_commands():
    """Replacement that introduces new LaTeX commands is rejected."""
    applicator = CVApplicator()
    replacement = _make_replacement(
        replacement_text=r"\textbf{Junior} Food Scientist with laboratory experience in fish cell lines.",
    )
    result_tex, applied = applicator.apply(SAMPLE_CV, [replacement])
    assert result_tex == SAMPLE_CV
    assert len(applied) == 0


def test_applicator_caps_at_three():
    """Only first 3 (by confidence) are ever applied."""
    applicator = CVApplicator()
    # 4 replacements in distinct non-overlapping text
    cv = "aaa bbb ccc ddd eee"
    replacements = [
        CVReplacement(section="Profile", original_text=text, replacement_text=text + "X",
                      reason="r", job_requirement_matched="x", confidence=conf)
        for text, conf in [("aaa", 0.95), ("bbb", 0.90), ("ccc", 0.85), ("ddd", 0.80)]
    ]
    result_tex, applied = applicator.apply(cv, replacements)
    assert len(applied) == 3
    assert "dddX" not in result_tex  # 4th was dropped


def test_applicator_preserves_original_string():
    """The original cv_tex string is never mutated (Python str is immutable, but document intent)."""
    applicator = CVApplicator()
    original_cv = SAMPLE_CV  # same reference
    replacement = _make_replacement()
    applicator.apply(SAMPLE_CV, [replacement])
    assert SAMPLE_CV == original_cv


def test_applicator_applies_multiple_valid_replacements():
    """Two non-overlapping valid replacements are both applied."""
    applicator = CVApplicator()
    cv = r"\begin{rSection}{Profile}First phrase. Second phrase.\end{rSection}"
    r1 = CVReplacement(section="Profile", original_text="First phrase.",
                       replacement_text="First phrase updated.", reason="r1",
                       job_requirement_matched="x", confidence=0.9)
    r2 = CVReplacement(section="Profile", original_text="Second phrase.",
                       replacement_text="Second phrase updated.", reason="r2",
                       job_requirement_matched="y", confidence=0.8)
    result_tex, applied = applicator.apply(cv, [r1, r2])
    assert len(applied) == 2
    assert "First phrase updated." in result_tex
    assert "Second phrase updated." in result_tex


@pytest.mark.parametrize("span,replacement,expected", [
    ("Reduced cycle time.", "Reduced cycle time by 40% in R&D #1_cells.", r"Reduced cycle time by 40\% in R\&D \#1\_cells."),
    ("Skills & Python, C", "Skills & C, Python 40%", r"Skills & C, Python 40\%"),
    ("Skills & Python, C", "Skills & C & Python", None),
    ("Reduced cycle time.", r"Reduced cycle time by 40\% in R\&D.", r"Reduced cycle time by 40\% in R\&D."),
])
def test_applicator_fits_source_and_records_inserted_text(span, replacement, expected):
    edit = _make_replacement(original_text=span, replacement_text=replacement)
    result, applied = CVApplicator().apply(span, [edit])
    assert result == (span if expected is None else expected)
    if expected is None:
        assert not applied
    else:
        assert len(applied) == 1
        assert applied[0].original_text == span
        assert applied[0].replacement_text == expected
        assert applied[0] is not edit
        assert edit.replacement_text == replacement


@pytest.mark.parametrize("visible", ["Reduced cycle time.", "Reduced\n  cycle time."])
def test_only_visible_body_match_changes(visible):
    anchor = "Reduced cycle time."
    prefix = ("% \\begin{document}\n% " + anchor + "\n"
              "\\newcommand{\\example}{" + anchor + "}\n"
              "\\begin{document}\n% \\end{document}\n% " + anchor + "\n")
    suffix = "\n\\end{document}\n" + anchor
    tex = prefix + visible + suffix
    edit = _make_replacement(original_text=anchor, replacement_text="Reduced time by 40%.")
    result, applied = CVApplicator().apply(tex, [edit])
    assert result == prefix + r"Reduced time by 40\%." + suffix
    assert applied[0].original_text == visible
    assert applied[0].replacement_text == r"Reduced time by 40\%."
    assert _locate(tex, anchor) == (len(prefix), len(prefix) + len(visible))


def test_match_after_document_end_is_skipped():
    tex = "\\begin{document}\nOther text.\n\\end{document}\nReduced cycle time."
    edit = _make_replacement(original_text="Reduced cycle time.", replacement_text="Improved time.")
    result, applied = CVApplicator().apply(tex, [edit])
    assert result == tex
    assert not applied


@pytest.mark.parametrize("prefix,visible", [(r"\% ", True), (r"\\% ", False), (r"\\\% ", True)])
def test_comment_backslash_parity(prefix, visible):
    tex = prefix + "Old sentence.\nTail."
    edit = _make_replacement(original_text="Old sentence.", replacement_text="New sentence.")
    result, applied = CVApplicator().apply(tex, [edit])
    assert bool(applied) is visible
    assert result == (tex.replace("Old", "New") if visible else tex)


def test_exact_visible_match_precedes_whitespace_match():
    tex = "% Old sentence.\nOld\n sentence.\nOld sentence."
    start = tex.rindex("Old sentence.")
    assert _locate(tex, "Old sentence.") == (start, start + len("Old sentence."))


@pytest.mark.asyncio
@pytest.mark.skipif(not shutil.which("tectonic") or not shutil.which("pdftotext"), reason="Tectonic and pdftotext required")
async def test_compiled_edit_retains_percent_and_tail(tmp_path):
    tex = ("\\documentclass{article}\n\\begin{document}\n"
           "Reduced cycle time. Tail sentence.\n\\end{document}\n")
    edit = _make_replacement(original_text="Reduced cycle time.", replacement_text="Reduced cycle time by 40% in R&D cells.")
    result, applied = CVApplicator().apply(tex, [edit])
    assert applied
    path = tmp_path / "cv.tex"
    path.write_text(result)
    pdf = await LaTeXCompiler().compile(path, tmp_path)
    text = subprocess.run([shutil.which("pdftotext"), str(pdf), "-"], check=True, capture_output=True, text=True).stdout
    assert "Reduced cycle time by 40% in R&D cells. Tail sentence." in " ".join(text.split())


def test_text_defined_only_in_the_preamble_is_edited():
    tex = ("% Robotics engineer\n\\newcommand{\\profile}{Robotics engineer}\n"
           "\\begin{document}\n\\profile\n\\end{document}\n")
    edit = _make_replacement(original_text="Robotics engineer", replacement_text="Welding engineer")
    result, applied = CVApplicator().apply(tex, [edit])
    assert applied
    assert result == tex.replace("{Robotics", "{Welding")


@pytest.mark.parametrize("heading", [
    "\\section*{Work Experience}", "\\begin{rSection}{Exp\\'erience}",
    "\\begin{rSection}{Formation}", "\\section{Certifications}",
    "% --- JOBPILOT:EXPERIENCE:START ---",
    "\\section{Skills and Experience}", "\\section{Summary of Experience}",
])
def test_no_edit_under_a_protected_heading(heading):
    cv = f"\\begin{{document}}\n{heading}\nBuilt Python services\n\\end{{document}}"
    out, applied = CVApplicator().apply(cv, [_make_replacement(
        original_text="Built Python services", replacement_text="Built Rust services")])
    assert out == cv and applied == []


@pytest.mark.parametrize("heading", [
    "\\section{Informations compl\\'ementaires}", "\\section{Skills}",
])
def test_edit_under_an_editable_heading_is_applied(heading):
    cv = (
        "\\begin{document}\n\\section{Experience}\nPython\n"
        f"{heading}\nPython\n\\end{{document}}"
    )
    out, _ = CVApplicator().apply(cv, [_make_replacement(
        original_text="Python", replacement_text="Rust")])
    assert out == cv.replace(f"{heading}\nPython", f"{heading}\nRust")
