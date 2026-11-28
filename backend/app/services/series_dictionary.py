"""0.52 ("series names"): what the app knows for certain about Marvel and DC series names.

Pure data, read by ``filename_parser`` (keys, collection lines) and ``series_names`` (the display name of a key).
Only entries that are certain go here: a name the publisher prints on its books and lists in its catalogue. A
name that is only likely stays out (the style rules and the user decide those); a smaller dictionary is better
than a wrong one. Every rule type says where it comes from.

Nothing here changes which series a file belongs to, except ``DOCTOR_NAMES`` ("Dr. Strange" is "Doctor
Strange") and ``MASTERWORKS`` (0.56: "Daredevil Masterworks" is "Marvel Masterworks: Daredevil", and the key
ignores "The" after the line: "Marvel Masterworks: The Incredible Hulk" == "Incredible Hulk Masterworks"): every
other rule only changes how a name is written (``series_key`` stays the same).
"""

# --- Aliases -------------------------------------------------------------------------------------------------
# Source: the publishers' own titles. Marvel and DC never title these characters' books with the abbreviation;
# "Dr." on a file is a scanner's or a shop's shortening. Only before these names (whole words): "Dr. Who" or
# "Dr. Strangelove" are other things and stay as they are.
DOCTOR_NAMES = ("Strange", "Doom", "Octopus", "Fate", "Aphra")

# Source: Marvel writes the agency's name with dots in every title ("Nick Fury, Agent of S.H.I.E.L.D.",
# "Agents of S.H.I.E.L.D."). Only an all-capital SHIELD or one after "Agent(s) of" is the agency: "The Shield" is
# another publisher's hero.
SHIELD = "S.H.I.E.L.D."

# Source: Marvel's title is always "Ms. Marvel" with the dot.
MS_MARVEL = "Ms. Marvel"

# --- Team-ups written with a slash ---------------------------------------------------------------------------
# Source: the titles as printed (logo and indicia): "Spider-Man/Deadpool" (Marvel 2016), "Batman/Lobo: Deadly
# Serious" (DC 2007), "Lobo/Demon: Hellowe'en" (DC 1996), "Hitman/Lobo: That Stupid Bastich" (DC 2000), "Ghost
# Rider/Blaze: Spirits of Vengeance" (Marvel 1992), "Daredevil/Black Widow: Abattoir" (Marvel 1993),
# "Spawn/Batman" (Image/DC 1994). A file name writes the slash as "-", " - " or a space ("Spider-Man-Deadpool"):
# the pair is joined with "/" and a subtitle after it takes ": ".
TEAM_UPS = (
    ("Spider-Man", "Deadpool"),
    ("Batman", "Lobo"),
    ("Lobo", "Demon"),
    ("Hitman", "Lobo"),
    ("Ghost Rider", "Blaze"),
    ("Daredevil", "Black Widow"),
    ("Spawn", "Batman"),
)

# --- Collection lines ----------------------------------------------------------------------------------------
# Source: Marvel's collection lines as titled on the books and in Marvel's catalogue.
# "<Character> Epic Collection" and "<Character> Modern Era Epic Collection": the line word follows the series,
# without a separator; the volume's own subtitle follows after ": " (it is the book's title, not the series).
EPIC_LINES = ("Epic Collection", "Modern Era Epic Collection")
# Licensed characters keep this qualifier inside the series name ("Rom Epic Collection: The Original Marvel
# Years", "Micronauts Epic Collection: The Original Marvel Years"); a subtitle after it is the volume's title.
EPIC_QUALIFIERS = ("The Original Marvel Years",)
# "<Line>: <series>": the part after the colon is the series itself ("Marvel Masterworks: The Amazing
# Spider-Man"); a volume subtitle after " - " is the book's title. Source: Marvel ("Marvel Masterworks", "Mighty
# Marvel Masterworks") and DC ("DC Finest: Batman"), the line first and a colon after it.
PREFIX_LINES = ("Mighty Marvel Masterworks", "Marvel Masterworks", "DC Finest")
# A line's name alone ("Marvel Masterworks") is never a series: every character has a series of its own in it
# ("Marvel Masterworks: Iron Man", "Marvel Masterworks: The Amazing Spider-Man").
# "<X> Masterworks" is the shop spelling of "Marvel Masterworks: <X>" (the digital shops list "Daredevil
# Masterworks" for Marvel's "Marvel Masterworks: Daredevil": one numbering, v01-v19 over both spellings). Only that
# plain shape is read so; "Iron Man" and "The Invincible Iron Man" stay two names (Tidy series names proposes their
# merge when their volume numbers do not overlap). A file of a known publisher other than Marvel keeps its name.
# "Mighty Marvel Masterworks" is another line, never joined with this one.
MASTERWORKS = "Marvel Masterworks"
# Lines written "<Line>: <character>" with no volume subtitle split off: one series per character.
# E.g. Marvel's "Marvel-Verse" books ("Marvel-Verse: Guardians of the Galaxy").
COLON_LINES = ("Marvel-Verse",)

# --- Names written exactly so --------------------------------------------------------------------------------
# Source: the title as Marvel/DC print it on the book and list it in their catalogue (series or collection).
# Used when a series' key matches; a user's own name still wins.
CANONICAL = (
    # Marvel
    "Carnage, U.S.A.",
    "Captain America: Sam Wilson",
    "Captain America: Steve Rogers",
    "Dark Reign: Elektra",
    "Daredevil: Born Again",
    "Doctor Strange, Sorcerer Supreme",
    "Elektra: Assassin",
    "Ghost Riders: Heaven's on Fire",
    "Iron Man: Enter the Mandarin",
    "Mary Jane & Black Cat",
    "Miles Morales: Spider-Man",
    "Peter Parker: The Spectacular Spider-Man",
    "Planet Hulk: Worldbreaker",
    "Spider-Man: Reign",
    "Steve Rogers: Super-Soldier",
    "The Death of Captain Marvel",
    "Thor: God of Thunder",
    "Venom: Lethal Protector",
    "Wolverine: Old Man Logan",
    # DC
    "Batman: Beyond the White Knight",
    "Batman: White Knight Presents: Harley Quinn",
    "Lobo: A Contract on Gawd",
    "Lobo: Death and Taxes",
    "Lobo: Infanticide",
    "Lobo: Portrait of a Bastich",
    "Lobo: Unamerican Gladiators",
    "Lobo Unbound",
)
