"""Keep line breaks in provenance while retaining Astropy's ECSV writer."""

import json
import os
import re


class EcsvTextWriter:
    """Pass table text through, escaping multiline YAML scalars in the header.

    Astropy emits a blank comment line for a literal newline in a single-
    quoted YAML value. Its ECSV reader drops blank comments before parsing
    YAML, which folds those line breaks to spaces. Explicit escapes survive.
    """

    def __init__(self, stream):
        self.stream = stream

    def write(self, text):
        if not text.startswith("# %ECSV ") or "\n# " + os.linesep not in text:
            return self.stream.write(text)

        from yaml import scan
        from yaml.tokens import ScalarToken

        end = re.search(r"^(?!# )", text, re.MULTILINE)
        if end is None:
            raise ValueError("Incomplete ECSV header")
        lines = text[: end.start()].split(os.linesep)
        header = "\n".join(line[2:] for line in lines[1:-1])
        parts = []
        cursor = 0
        # Scan the machine-written YAML without constructing tagged objects.
        for token in scan(header):
            if (
                isinstance(token, ScalarToken)
                and token.style == "'"
                and "\n" in token.value
            ):
                parts.append(header[cursor : token.start_mark.index])
                parts.append(json.dumps(token.value, ensure_ascii=False))
                cursor = token.end_mark.index
        if not parts:
            return self.stream.write(text)
        parts.append(header[cursor:])
        encoded = "".join(parts).replace("\n", os.linesep + "# ")
        self.stream.write(lines[0] + os.linesep + "# " + encoded + os.linesep)
        self.stream.write(text[end.start() :])
        return len(text)
