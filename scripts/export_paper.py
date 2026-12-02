#!/usr/bin/env python3
"""Export a textual Markdown companion; the PDF remains the layout authority.

Requires Pandoc, not required by the numerical offline pipeline. Native TikZ is linked
to its editable source instead of silently disappearing during Markdown conversion.
"""
import argparse
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def render():
    source = (ROOT / "latex/main.tex").read_text()
    title = re.search(r"\\title\{([^\n]+)\}", source).group(1)
    abstract = re.search(r"\\begin\{abstract\}(.*?)\\end\{abstract\}", source, re.S).group(1)
    # Pandoc treats the optional full-width title block as layout and drops it,
    # including its abstract. Remove only our reading-copy column wrapper.
    source = source.replace(r"\twocolumn[\begin{@twocolumnfalse}\maketitle", r"\maketitle")
    source = source.replace(r"\vspace{1em}\end{@twocolumnfalse}]", "")
    # Convert title/abstract from metadata to visible Markdown, using Pandoc's existing
    # LaTeX macro expansion for the generated result macros in the abstract.
    source = re.sub(r"\\begin\{abstract\}.*?\\end\{abstract\}",
                    lambda _: "\\section*{Abstract}\n" + abstract, source, flags=re.S)
    source = re.sub(r"\\input\{(figures/[^}]+)\}",
                    lambda m: r"\href{latex/" + m[1] + ".tex}{Editable diagram source; see the PDF for the rendered figure.}", source)
    result = subprocess.run(["pandoc", "--from=latex", "--to=gfm+tex_math_dollars",
                             "--citeproc", "--bibliography=references.bib", "--wrap=none"],
                            input=source, text=True, cwd=ROOT / "latex", capture_output=True, check=True)
    header = (f"# {title}\n\n"
              "Text companion generated from [the LaTeX source](latex/main.tex) by "
              "`python3 scripts/export_paper.py`; edit the source, not this file. The PDF built "
              "from that source is the authority for diagrams, table layout and equation "
              "cross-references.\n\n")
    # Pandoc counts only the tables that keep an anchor, so its table numbers drift; number
    # them as LaTeX does, by the order of the table labels in the source and its last section.
    closing = (ROOT / "latex/ieee-access/acknowledgment.tex").read_text()
    numbers = {label: str(n) for n, label in
               enumerate(re.findall(r"\\label\{(tab:[^}]+)\}", source + closing), 1)}
    body = re.sub(r'(data-reference="(tab:[^"]+)">)[^<]*(</a>)',
                  lambda m: m[1] + numbers[m[2]] + m[3], result.stdout)
    return header + body


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    content = render()
    target = ROOT / "paper.md"
    if args.check:
        if target.read_text() != content:
            raise SystemExit("paper.md is stale; run scripts/export_paper.py")
        print("Markdown companion matches the current source")
    else:
        target.write_text(content)
        print("wrote paper.md")


if __name__ == "__main__":
    main()
