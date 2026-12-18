# third-party data

weltsuche's own code is under the MIT licence (see LICENSE). this file names
the data from others that the repository carries, and the terms it comes
under.

## the package

`weltsuche/` includes Python modules, `config.example.py` and
`turso_pages.mjs`. the optional [Turso](https://github.com/tursodatabase/turso)
engine is installed separately via npm. one module holds tables from others:

- `weltsuche/legacyfonts.py`: the kruti dev 010 and walkman chanakya 905
  tables follow sil international's teckit maps `KrutiDev010.map` and
  `W-C-905.map` from [silnrsi/wsresources](https://github.com/silnrsi/wsresources)
  (`scripts/Deva/legacy/`), under the MIT licence quoted below. the
  sequences the sil maps lack follow the technical hindi converters in
  [sanskrit-coders/tech_hindi_font_converters](https://github.com/sanskrit-coders/tech_hindi_font_converters),
  a repository that states no licence; no code of it is copied, only which
  unicode text a font's code stands for, a fact of the font's layout, and
  each such sequence was checked against the glyphs real pdfs draw. where
  the sources disagreed, those glyphs decided (see the module's comments).

the licence of silnrsi/wsresources:

```
The MIT License (MIT)

Copyright (c) 2016-2019 SIL International

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

the map files themselves carry `Copyright (c) 2006 SIL International`
(`KrutiDev010.map`).

## test pages

- `tests/pages/iuphar/`: trimmed rows of the iuphar/bps guide to
  pharmacology's download files (gtopdb 2026.3.1 of 2026-10-12). the guide's
  database is under the
  [open database license (odbl)](https://opendatacommons.org/licenses/odbl/)
  and its contents under
  [cc by-sa 4.0](https://creativecommons.org/licenses/by-sa/4.0/)
  ([about the guide](https://www.guidetopharmacology.org/about.jsp)); these
  rows are shared under the same terms. source: the iuphar/bps guide to
  pharmacology, https://www.guidetopharmacology.org. citation: Harding SD et
  al., The IUPHAR/BPS Guide to PHARMACOLOGY in 2026, Nucleic Acids Research
  54(D1):D1446-D1456, doi:10.1093/nar/gkaf1067.
- every other saved page under `tests/` and its terms:
  [tests/pages/README.md](tests/pages/README.md).

## data the engines return

what the engines and pages return at run time stays under its sources' own
terms. the rxnorm and rxclass engines carry the national library of
medicine's notice, quoted in the [readme](README.md#licence).
