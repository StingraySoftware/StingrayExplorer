# Supplementary licence material

These resources fill gaps in the installed package licence files. The staged
notice provenance identifies which exact component versions use each source.
The upstream texts and package metadata were checked on 19 December 2026.

| Resource | Provenance |
|---|---|
| `gcc-16.2.0/COPYING3` | [GCC 16.2.0 release licence](https://raw.githubusercontent.com/gcc-mirror/gcc/refs/tags/releases/gcc-16.2.0/COPYING3). Every word of the rendered upstream file matches the unmodified local GPLv3 document from Poppler 26.12.0 after whitespace normalization. The copied 674-line file matches the upstream file's reported line count. SHA-256 `8ceb4b9ee5adedde47b31e975c1d90c73ad27b6b165a1dcd80c7c545eb65b903`. |
| `gcc-16.2.0/COPYING.RUNTIME` | [GCC 16.2.0 release runtime exception](https://raw.githubusercontent.com/gcc-mirror/gcc/refs/tags/releases/gcc-16.2.0/COPYING.RUNTIME). The local GCC 16.2.0 copy matches all words of the rendered upstream file after whitespace normalization. The copied 73-line file has SHA-256 `9d6b43ce4d8de0c878bf16b54d8e7a10d9bd42b75178153e3af6a815bdc90f74`. |
| `upstream/abs-svg-path-0.1.1-LICENSE.txt` | [Upstream package manifest](https://raw.githubusercontent.com/jkroso/abs-svg-path/master/package.json), [source](https://raw.githubusercontent.com/jkroso/abs-svg-path/master/index.js) and [licence](https://raw.githubusercontent.com/jkroso/abs-svg-path/master/License). The manifest identifies 0.1.1, the complete source matches the installed source after whitespace normalization, and the complete licence matches the installed `parse-svg-path` 0.2.0 licence after whitespace normalization. The latter was copied unchanged (SHA-256 `2d5ffdfe09268750ba687a149db8392038772e7f156db3a98b615a7de0cab76e`). |
| `upstream/array-bounds-1.0.1-COPYRIGHT.txt` | Current [upstream package manifest](https://raw.githubusercontent.com/dy/array-bounds/master/package.json) declares 1.0.1, [complete source](https://raw.githubusercontent.com/dy/array-bounds/master/index.js) matches the installed source after whitespace normalization (installed SHA-256 `788a4f182d7c26494d127cca03dad55bdb90069b7fae753591aff1321afecb0b`), and the [upstream licence](https://raw.githubusercontent.com/dy/array-bounds/master/license) supplies the preserved copyright line (SHA-256 `d262d1a9f1043c31f7695c64166d3e3ca00ab47a5a32b21185e435aac11f0917`). The complete permission, inclusion and warranty paragraphs match the local standard MIT terms after whitespace normalization. This is supplementary current upstream evidence. The original npm publication omitted a licence file, and historical attribution completeness remains under review. |
| `upstream/hsluv-0.0.3-COPYRIGHT.txt` | Two copyright lines from the [official 0.0.3 source tag](https://raw.githubusercontent.com/hsluv/hsluv-javascript/v0.0.3/LICENSE). Its [README](https://raw.githubusercontent.com/hsluv/hsluv-javascript/v0.0.3/README.md) identifies the original project and has the matching 0.0.3 changelog. The tagged licence grant matches `standard/MIT-terms.txt` word for word after whitespace normalization. |
| `standard/MIT-terms.txt` | The unmodified permission, notice-inclusion and warranty paragraphs from the locally installed React 19.3.1 licence. All their words match the [SPDX MIT text](https://raw.githubusercontent.com/spdx/license-list-data/main/text/MIT.txt) after whitespace normalization. The applicable component attribution is preserved separately. SHA-256 `f9c4c77baa3828004ee54b8a4f2db2e88ed44a6237a493965bf551fac0fcb62d`. |
| `standard/Apache-2.0.txt` | Standard [Apache 2.0 text](https://www.apache.org/licenses/LICENSE-2.0.txt), copied unchanged from the locally installed EJS 3.1.10 licence. Its full text matches the official document after whitespace normalization. SHA-256 `cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30`. |

`reviewed_npm.json` binds each assessed npm package to its exact name, version,
lockfile integrity and, where applicable, the SHA-256 of the installed file
that provides its notice or corroborates the upstream source. The listed
line ranges refer to the unmodified installed files. Upstream source
attributions and standard terms are separately identified in the staged
provenance. Where the source contains an attribution but omits full licence
terms, the standard terms are supplied separately.

GCC runtime redistribution requires review of applicable corresponding-source
obligations and any additional source-file notices. FreeType distribution
requires review of the credit clause or other terms of the selected licence.
These supplementary resources document the texts and their provenance for
the release review.
