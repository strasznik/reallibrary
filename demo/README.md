# The demo library

A small library of old comics, e-books, magazines, audiobooks and films for trying RealLibrary and for the
screenshots in the main [README](../README.md). Nothing of it is stored in this repository: `manifest.json` lists
where every file comes from, and `fetch_demo.py` downloads it for you (about 950 MB of downloads, 1 GB on disk).

The script is a developer tool. The application itself downloads no content, except the web pages somebody saves
as articles (with their pictures) and the YouTube videos an administrator saves in the experimental YouTube section;
both sections are off unless turned on.

## The rule

Every item must be free **both** in the United States **and** in the European Union, or be given to the public domain
by its maker (CC0 or a public domain dedication):

- **United States:** published before 1931 (the term of 95 years after publication has ended).
- **European Union:** every author died in 1955 or earlier (70 years after the death of the last author). "Author"
  here means everyone whose work is in the file: writer, illustrator, translator, the painter of a cover picture, and
  for a film its director and writer. The films are silent and are stored without a sound track, so no later music
  comes with them.
- **Dedications:** Standard Ebooks gives its own work on each edition to the public domain with CC0 1.0. LibriVox
  readers give their recordings to the public domain; the texts they read meet the two points above.

How each item was checked: death years in Wikidata; year, publisher and holding library on the page of the scan (the
Internet Archive item of a library copy, the university collection of the newspaper pages); translators, illustrators
and cover paintings in the colophon of each e-book. Scans of original editions were chosen over modern reprints,
restorations and recoloured versions. What could not be confirmed was left out.

The list was checked on **2026-11-28**. This is the reasoning of the project's maintainers and **no legal advice**:
copyright terms differ between countries and have exceptions, sources change, and you are responsible for what you
download and how you use it. If you find an item that does not meet the rule, please open an issue.

## Fetching it

```bash
python3 demo/fetch_demo.py --dest ./demo-library     # Python 3.11+, standard library only
python3 demo/fetch_demo.py --help
```

- Files are downloaded one after another, each checked against the SHA-256 in the manifest. A file that does not
  match stops the run with a message and is not kept.
- Start it again after an interruption: files that are already there with the right hash are skipped.
- `--kind comic --kind book` fetches only some kinds; `--check` compares a folder with the manifest without any
  download.
- The comic archives of *The Yellow Kid* are built on your machine from single page scans (one newspaper page is one
  page of the archive; the same bytes on every machine). The films are cut with `ffmpeg`, which must be installed for
  them: the sound track and the cards that were added to the files later are removed. The downloaded sources of built
  files wait in `<dest>.fetch-cache` and are removed after a complete run.
- Sources replace their files now and then (Standard Ebooks releases corrected editions, the Internet Archive makes
  its PDF files again). The script then reports a wrong SHA-256 for that file: the manifest needs a new check, not a
  switch that skips it.

## Trying it in a throw-away instance

The folder has the layout the setup wizard proposes (`Comics/`, `Books/`, `Magazines/`, `Audiobooks/`, `Videos/`
and the inbox `Dump/`). Point a fresh instance with an empty data folder at it, for example with the development
commands of [`docs/DEVELOPMENT.md`](../docs/DEVELOPMENT.md):

```bash
cd backend
RC_DATA_DIR=/tmp/rl-demo/data RC_LIBRARY_DIR=/path/to/demo-library RC_STATIC_DIR=../frontend/dist \
  .venv/bin/uvicorn app.main:app --port 8765
```

Open it, go through the setup wizard (keep the proposed folders, no online services needed) and let the first scan
finish. Three files wait in `Dump/` so you can see how new files get a proposal before anything is moved. RealLibrary
writes small sidecar files next to the items and moves what you accept from the Dump, so use a copy if you want to keep
the fetched folder as it is.

## What is in it

One row per work; "Files" counts the files of the work (the tracks of an audiobook). The exact download addresses,
hashes and the reasoning for each file are in [`manifest.json`](manifest.json).

### Comics

| Title | Creators | Year | Files | Source |
|---|---|---|---|---|
| Max and Maurice: A Juvenile History in Seven Tricks | Wilhelm Busch (d. 1908, author and artist); Charles Timothy Brooks (d. 1883, translator) | 1871 | 1 | <https://archive.org/details/maxmauricejuveni00busc> |
| Plish and Plum | Wilhelm Busch (d. 1908, author and artist); Charles Timothy Brooks (d. 1883, translator) | 1883 | 1 | <https://archive.org/details/plishplum00busc_0> |
| Stuff and Nonsense | A. B. Frost (d. 1928, author and artist) | 1884 | 1 | <https://archive.org/details/stuffnonsense00frosrich> |
| Carlo | A. B. Frost (d. 1928, author and artist) | 1913 | 1 | <https://archive.org/details/carlo00fros> |
| The Hole Book | Peter Newell (d. 1924, author and artist) | 1908 | 1 | <https://archive.org/details/holebook00newe> |
| The Rocket Book | Peter Newell (d. 1924, author and artist) | 1912 | 1 | <https://archive.org/details/rocketbook00newe> |
| The Yellow Kid, part 1: Hogan's Alley in the New York World, 1895 | Richard F. Outcault (d. 1928, artist) | 1895 | 1 | <https://cartoons.osu.edu/digital_albums/yellowkid/1895/1895.htm> |
| The Yellow Kid, part 2: Hogan's Alley in the New York World, January to April 1896 | Richard F. Outcault (d. 1928, artist) | 1896 | 1 | <https://cartoons.osu.edu/digital_albums/yellowkid/1896/1896.htm> |
| The Yellow Kid, part 3: Hogan's Alley in the New York World, May and June 1896 | Richard F. Outcault (d. 1928, artist) | 1896 | 1 | <https://cartoons.osu.edu/digital_albums/yellowkid/1896/1896.htm> |
| The Yellow Kid, part 4: Strips in the New York Journal, December 1896 to May 1897 | Richard F. Outcault (d. 1928, artist) | 1897 | 1 | <https://cartoons.osu.edu/digital_albums/yellowkid/1897/1897.htm> |
| The Yellow Kid, part 5: Ryan's Arcade in the New York Journal, autumn 1897 | Richard F. Outcault (d. 1928, artist) | 1897 | 1 | <https://cartoons.osu.edu/digital_albums/yellowkid/1897/1897.htm> |
| The Yellow Kid, part 6: Ryan's Arcade in the New York Journal, winter 1897-1898 | Richard F. Outcault (d. 1928, artist) | 1898 | 1 | <https://cartoons.osu.edu/digital_albums/yellowkid/1898/1898.htm> |

### E-books

| Title | Creators | Year | Files | Source |
|---|---|---|---|---|
| A Study in Scarlet | Arthur Conan Doyle (d. 1930, author); Briton Rivière (d. 1920, cover painting) | 1887 | 1 | <https://standardebooks.org/ebooks/arthur-conan-doyle/a-study-in-scarlet> |
| The Sign of the Four | Arthur Conan Doyle (d. 1930, author); Emile Claus (d. 1924, cover painting) | 1890 | 1 | <https://standardebooks.org/ebooks/arthur-conan-doyle/the-sign-of-the-four> |
| The Adventures of Sherlock Holmes | Arthur Conan Doyle (d. 1930, author); Thomas Eakins (d. 1916, cover painting) | 1892 | 1 | <https://standardebooks.org/ebooks/arthur-conan-doyle/the-adventures-of-sherlock-holmes> |
| The Hound of the Baskervilles | Arthur Conan Doyle (d. 1930, author); Caspar David Friedrich (d. 1840, cover painting) | 1902 | 1 | <https://standardebooks.org/ebooks/arthur-conan-doyle/the-hound-of-the-baskervilles> |
| The Wonderful Wizard of Oz | L. Frank Baum (d. 1919, author); Joseph Anton Koch (d. 1839, cover painting) | 1900 | 1 | <https://standardebooks.org/ebooks/l-frank-baum/the-wonderful-wizard-of-oz> |
| The Marvelous Land of Oz | L. Frank Baum (d. 1919, author); Paul Gauguin (d. 1903, cover painting) | 1904 | 1 | <https://standardebooks.org/ebooks/l-frank-baum/the-marvelous-land-of-oz> |
| The Time Machine | H. G. Wells (d. 1946, author); Paul Cézanne (d. 1906, cover painting) | 1895 | 1 | <https://standardebooks.org/ebooks/h-g-wells/the-time-machine> |
| The War of the Worlds | H. G. Wells (d. 1946, author); Unknown painter of the 17th century (d. before 1800, cover painting) | 1898 | 1 | <https://standardebooks.org/ebooks/h-g-wells/the-war-of-the-worlds> |
| Alice's Adventures in Wonderland | Lewis Carroll (d. 1898, author); John Tenniel (d. 1914, illustrator); Ivan Shishkin (d. 1898, cover painting) | 1865 | 1 | <https://standardebooks.org/ebooks/lewis-carroll/alices-adventures-in-wonderland/john-tenniel> |
| Frankenstein | Mary Shelley (d. 1851, author); Percy Bysshe Shelley (d. 1822, preface); Giuseppe Arcimboldo (d. 1593, cover painting) | 1818 | 1 | <https://standardebooks.org/ebooks/mary-shelley/frankenstein> |
| Dracula | Bram Stoker (d. 1912, author); Joseph Magnus Stäck (d. 1868, cover painting) | 1897 | 1 | <https://standardebooks.org/ebooks/bram-stoker/dracula> |
| Treasure Island | Robert Louis Stevenson (d. 1894, author); N. C. Wyeth (d. 1945, cover painting) | 1883 | 1 | <https://standardebooks.org/ebooks/robert-louis-stevenson/treasure-island> |
| The Adventures of Tom Sawyer | Mark Twain (d. 1910, author); Eastman Johnson (d. 1906, cover painting) | 1876 | 1 | <https://standardebooks.org/ebooks/mark-twain/the-adventures-of-tom-sawyer> |
| Around the World in Eighty Days | Jules Verne (d. 1905, author); George Makepeace Towle (d. 1893, translator); Isaac Levitan (d. 1900, cover painting) | 1873 | 1 | <https://standardebooks.org/ebooks/jules-verne/around-the-world-in-eighty-days/george-makepeace-towle> |
| The Picture of Dorian Gray | Oscar Wilde (d. 1900, author); John Collier (d. 1934, cover painting) | 1890 | 1 | <https://standardebooks.org/ebooks/oscar-wilde/the-picture-of-dorian-gray> |
| Moby-Dick | Herman Melville (d. 1891, author); Albert Pinkham Ryder (d. 1917, cover painting) | 1851 | 1 | <https://standardebooks.org/ebooks/herman-melville/moby-dick> |

### Magazines

| Title | Creators | Year | Files | Source |
|---|---|---|---|---|
| Harper's Weekly, vol. 1 no. 1 (1857-01-03) | Unsigned staff and contributors of 1857 (Harper & Brothers, New York) (d. before 1956, writers and engravers) | 1857 | 1 | <https://archive.org/details/sim_harpers-weekly_1857-01-03_1_1> |
| Harper's Weekly, vol. 1 no. 2 (1857-01-10) | Unsigned staff and contributors of 1857 (Harper & Brothers, New York) (d. before 1956, writers and engravers) | 1857 | 1 | <https://archive.org/details/sim_harpers-weekly_1857-01-10_1_2> |
| Harper's Weekly, vol. 1 no. 3 (1857-01-17) | Unsigned staff and contributors of 1857 (Harper & Brothers, New York) (d. before 1956, writers and engravers) | 1857 | 1 | <https://archive.org/details/sim_harpers-weekly_1857-01-17_1_3> |

### Audiobooks

| Title | Creators | Year | Files | Source |
|---|---|---|---|---|
| The Time Machine (LibriVox recording) | H. G. Wells (d. 1946, author); Mark F. Smith (gave the recording to the public domain (LibriVox), reader); Leonardo da Vinci (d. 1519, drawing on the cover) | 1895 | 13 | <https://archive.org/details/time_machine_ms_librivox> |
| A Christmas Carol (LibriVox recording) | Charles Dickens (d. 1870, author); LibriVox volunteers (Mark Bradford, Kara Shallenberg, Kristen McQuillin, Hugh McGuire, Bill Stackpole) (gave the recording to the public domain (LibriVox), readers); John Leech (d. 1864, illustration on the cover) | 1843 | 6 | <https://archive.org/details/A_Christmas_Carol> |

### Films

| Title | Creators | Year | Files | Source |
|---|---|---|---|---|
| Workers Leaving the Lumière Factory (La Sortie de l'usine Lumière à Lyon) | Louis Lumière (d. 1948, director) | 1895 | 1 | <https://archive.org/details/LaSortieDeLUsineLumireLyon> |
| The Sea (La Mer) | Louis Lumière (d. 1948, director) | 1895 | 1 | <https://archive.org/details/LaMer_726> |
| A Trip to the Moon (Le Voyage dans la Lune) | Georges Méliès (d. 1938, director and writer) | 1902 | 1 | <https://archive.org/details/ATripToTheMoonGeorgeMelies> |
| The Great Train Robbery | Edwin S. Porter (d. 1941, director and writer) | 1903 | 1 | <https://archive.org/details/fc-fc-3898> |
| Gertie the Dinosaur | Winsor McCay (d. 1934, director, writer and animator) | 1914 | 1 | <https://archive.org/details/Gertie> |

Scan credits: the pages of *The Yellow Kid* are tear sheets of the San Francisco Academy of Comic Art Collection at
The Ohio State University Billy Ireland Cartoon Library & Museum; the picture albums are library copies digitised for
the Internet Archive (New York Public Library, Library of Congress, University of California Libraries, Smithsonian
Libraries); *Harper's Weekly* comes from the Internet Archive's microfilm collection; *The Great Train Robbery* is a
copy of the United States National Archives; e-books by Standard Ebooks; audiobooks by LibriVox volunteers.

## Changing the list

`manifest.json` has one entry per file: `kind`, `title`, `creators` (name, role, year of death), `published`,
`source_url` and `page_url`, `status` (one sentence for the United States and one for the European Union), `sha256`,
`size` and `dest` (the path inside the library). A built file has `recipe` (`cbz` or `ffmpeg`) and `built_from` (the
source addresses with their hashes) instead of `source_url`. The tests in `backend/tests/test_demo_fetch.py` check
the manifest against the rule (death years, publication years) and that the table above matches it;
`python3 demo/fetch_demo.py --table` prints the table.
