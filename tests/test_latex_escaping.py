"""LaTeX edits preserve source structure and escape new prose punctuation."""
import pytest


def test_escape_latex_one_pass():
    from backend.latex.escaping import escape_latex
    from backend.latex.injector import _escape_latex

    value = "\\&%$#_{}^~\x00"
    expected = r"\textbackslash{}\&\%\$\#\_\{\}\textasciicircum{}\textasciitilde{}" + "\x00"
    assert escape_latex(value) == expected
    assert _escape_latex is escape_latex


@pytest.mark.parametrize("span,replacement,placeholders,expected", [
    pytest.param("Rate", "40%", (), r"40\%", id="live-percent"),
    pytest.param("Rate", r"40\%", (), r"40\%", id="escaped-percent"),
    pytest.param("Rate", r"40\\%", (), None, id="new-linebreak"),
    pytest.param(r"Rate\\", r"40\\%", (), r"40\\\%", id="linebreak-live-percent"),
    pytest.param("Text", "Text\\", (), None, id="trailing-backslash"),
    pytest.param("Text", r"\textbf{Text}", (), None, id="new-command"),
    pytest.param(r"\textbf{Old}", r"\textbf{New}", (), r"\textbf{New}", id="existing-command"),
    pytest.param(r"\section{Old}", r"\section*{New}", (), None, id="star-is-distinct"),
    pytest.param("Skills & Python, C", "Skills & C, Python 40%", (), r"Skills & C, Python 40\%", id="table-row"),
    pytest.param("Skills & Python, C", "Skills & C & Python", (), None, id="extra-table-cell"),
    pytest.param("Skills & Python, C", "Skills Python, C", (), None, id="missing-table-cell"),
    pytest.param(r"\href{https://x.example/a_b}{Site}", r"\href{https://x.example/a_b}{Site}", (), r"\href{https://x.example/a_b}{Site}", id="href"),
    pytest.param("Old % fixed\nTail", "New % fixed\nTail", (), "New % fixed\nTail", id="same-comment"),
    pytest.param("Old % fixed\nTail", "New % changed\nTail", (), None, id="changed-comment"),
    pytest.param("Old % fixed\nTail", "New % fixed Tail", (), None, id="joined-comment"),
    pytest.param("Old % fixed\n", "New % fixed", (), None, id="comment-newline"),
    pytest.param("Old % fixed", "New % fixed", (), "New % fixed", id="comment-at-eof"),
    pytest.param("Old % fixed\nTail", "New Tail", (), None, id="removed-comment"),
    pytest.param("Old % fixed\nTail", "New % fixed\n40%", (), None, id="extra-comment"),
    pytest.param("A % one\nB % two", "A % two\nB % one", (), None, id="comment-order"),
    pytest.param("Old % & # _ $ ^ { } ~\n", "New & # _ $ ^ { } ~ % & # _ $ ^ { } ~\n", (), "New " + r"\& \# \_ \$ \textasciicircum{} \{ \} \textasciitilde{}" + " % & # _ $ ^ { } ~\n", id="ignore-comment-punctuation"),
    pytest.param("Old % note\n", "New % \\unknown {note}\n", (), None, id="changed-comment-command"),
    pytest.param("Old % \\'{note\n}Tail", "New % \\'{note\nTail", (), None, id="comment-accent-boundary"),
    pytest.param("Old", "& # _ $ ^ ~", (), r"\& \# \_ \$ \textasciicircum{} \textasciitilde{}", id="prose-specials"),
    pytest.param("$x^2$", "$y^3$", (), "$y^3$", id="math-counts"),
    pytest.param("$x$", "$x", (), None, id="dollar-count"),
    pytest.param("x^2", "x^2^3", (), None, id="caret-count"),
    pytest.param("#1", "#1 #2", (), None, id="hash-count"),
    pytest.param("a_b", "a_b_c", (), None, id="underscore-count"),
    pytest.param("{Old}", "{New}", (), "{New}", id="same-braces"),
    pytest.param("{Old}", "}New{", (), None, id="brace-order"),
    pytest.param("{Old}", "{{New}", (), None, id="extra-brace"),
    pytest.param(r"\textbf{keen} on R", "Keen, 40% & more", (), r"Keen, 40\% \& more", id="formatting-dropped"),
    pytest.param(r"\textbf{A}, \href{u_v}{B}", r"\href{u_v}{B}, \textbf{A}", (), r"\href{u_v}{B}, \textbf{A}", id="commands-reordered"),
    pytest.param(r"$\sim$10 years", "about 10 years", (), "about 10 years", id="math-dropped"),
    pytest.param(r"Old} tail", "New tail", (), None, id="unbalanced-span"),
    pytest.param(r"\begin{itemize} Old", "New", (), None, id="half-environment"),
    pytest.param("Old", "{New}", (), r"\{New\}", id="escape-braces"),
    pytest.param("A~B~C", "A B~C", (), "A B~C", id="fewer-tildes"),
    pytest.param("worked at", "worked for 5~years at", (), "worked for 5~years at", id="tie"),
    pytest.param("Old", "about ~40%", (), r"about \textasciitilde{}40\%", id="tilde-about"),
    pytest.param("Old", "10~15 people", (), r"10\textasciitilde{}15 people", id="tilde-range"),
    pytest.param("A~B", "A~B~C", (), None, id="extra-tilde"),
    pytest.param("Old", r"\'e", (), r"\'e", id="accent"),
    pytest.param("Old", r"\'{e}", (), r"\'{e}", id="braced-accent"),
    pytest.param("Old", r"\'{%}", (), r"\'{\%}", id="accent-live-percent"),
    pytest.param("Old", r"\%\&\#\_\$\{\}\'\`\"\^\~\=\.\-\,\/\ \@", (), r"\%\&\#\_\$\{\}\'\`\"\^\~\=\.\-\,\/\ \@", id="safe-symbols"),
    pytest.param(r"\(x\)", r"\(y\)", (), r"\(y\)", id="same-controls"),
    pytest.param(r"\(x\)", r"\)y\(", (), None, id="control-order"),
    pytest.param(r"\[x\]", "y", (), None, id="removed-controls"),
    pytest.param("Old", "\\\nNew", (), None, id="newline-control"),
    pytest.param("Old", "{company_name}", ("{company_name}",), "{company_name}", id="placeholder"),
    pytest.param("Old", "{company_name}", (), r"\{company\_name\}", id="non-placeholder"),
],)
def test_fit_latex_edit_rules(span, replacement, placeholders, expected):
    from backend.latex.escaping import fit_latex_edit

    assert fit_latex_edit(replacement, span, placeholders) == expected
