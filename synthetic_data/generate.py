#!/usr/bin/env python3
# SCDIF Toolkit — Copyright (c) 2026 Vikram Kulkarni
# SPDX-License-Identifier: MIT
# Licensed under the MIT License. See LICENSE.txt in the project root.
"""
SCDIF synthetic dataset generator (pure standard library).

Creates a clean, referentially-valid SCDIF dataset under this script's folder:
  synthetic_data/data/out_<code>.dat   (TAB-delimited, CRLF, padded to documented field count)
  synthetic_data/documents/<subfolder>/...  (real .docx/.pdf/.txt files)

Run:  python3 synthetic_data/generate.py [people] [--profile NAME]
Deterministic (seeded). Re-running overwrites the previous output.

The record layout comes from a profile in ../profiles (default j10-v4, the
published standard). Pass --profile to generate a vendor dialect instead; the
emitter fills any field this script does not know about from that field's
declared role, so a vendor's extra columns cost no code here.

Requires Python 3.11 or newer (for the standard library's tomllib); no other
dependencies.
"""
import os, io, sys, shutil, random, zipfile, datetime

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "profiles"))
from scdif_profile import load, ProfileError

random.seed(20260619)
BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
DOCS = os.path.join(BASE, "documents")

# ---------------------------------------------------------------- profile
def pick_profile():
    """--profile NAME (or -p NAME); defaults to the published standard."""
    argv = sys.argv[1:]
    name = "j10-v4"
    for flag in ("--profile", "-p"):
        if flag in argv:
            i = argv.index(flag)
            if i + 1 >= len(argv):
                sys.exit("%s needs a profile name, e.g. %s tn-sample-spec" % (flag, flag))
            name = argv[i + 1]
            del argv[i:i + 2]
    sys.argv = [sys.argv[0]] + argv
    try:
        return load(name)
    except ProfileError as exc:
        sys.exit("Could not load profile %r:\n  %s" % (name, exc))

PROFILE = pick_profile()
SER     = PROFILE.get("serialization", {})
RECORDS = PROFILE["record"]

# ---------------------------------------------------------------- emitter
rows = {code: [] for code in RECORDS}
_dropped = {}        # field names supplied but absent from this profile
_synthesized = {}    # fields this script did not supply, filled from their role
_narrowed = {}       # fields where a profile's closed value set overrode our pool

def _clean(v):
    """No TAB or CRLF may appear inside a field; CRLF becomes a pipe per the spec."""
    s = '' if v is None else str(v)
    return s.replace('\t', ' ').replace('\r\n', '|').replace('\r', '|').replace('\n', '|')

def emit(code, values):
    """Append one record, ordered and padded to the active profile.

    `values` is keyed by FIELD NAME, so inserting or moving a field in a
    profile does not disturb this script. Names the profile does not define
    are dropped (and counted); fields left unsupplied are synthesized from
    their role. A record type absent from the profile emits nothing at all.
    """
    rec = RECORDS.get(code)
    if rec is None:
        return
    fields = rec["fields"]
    known = {f["name"] for f in fields}
    for name in values:
        if name not in known:
            _dropped.setdefault(code, set()).add(name)

    out, so_far = [], {}
    for f in fields:
        name = f["name"]
        if name in values:
            val = _clean(values[name])
            # A profile may NARROW an open value set to a closed one. Honour it:
            # this script's pools describe the standard, and emitting a value the
            # active profile forbids would only make the validator reject our own
            # output. The substitution is reported rather than done silently.
            if (f.get("role") == "enum" and f.get("closed") and f.get("values")
                    and val and val not in f["values"]):
                val = random.choice(f["values"])
                _narrowed.setdefault(code, set()).add(name)
        else:
            val = _clean(synth(code, f, so_far))
            # `literal` is fixed by the schema and `unused` is empty by
            # definition; neither is an invented value worth reporting.
            if val != '' and f.get("role") not in ("literal", "unused"):
                _synthesized.setdefault(code, set()).add(name)
        so_far[name] = val
        out.append(val)
    rows[code].append(out)

# ---------------------------------------------------------------- scale (interactive)
MIN_PEOPLE = 100
def ask_people():
    """Number of 1A (person) records to generate. Optional CLI arg; otherwise prompt. Minimum 100."""
    if len(sys.argv) > 1:
        try:
            n = int(sys.argv[1])
        except ValueError:
            sys.exit("Invalid people count: %r (must be a whole number >= %d)" % (sys.argv[1], MIN_PEOPLE))
        if n < MIN_PEOPLE:
            sys.exit("People count must be at least %d (got %d)." % (MIN_PEOPLE, n))
        return n
    while True:
        try:
            raw = input("How many people (1A) records should I create? (minimum %d): " % MIN_PEOPLE).strip()
        except EOFError:
            sys.exit("\nNo input provided. Re-run and enter a number, or pass it as an argument: "
                     "python3 generate.py 500")
        if not raw.lstrip('+').isdigit():
            print("  Please enter a whole number."); continue
        n = int(raw)
        if n < MIN_PEOPLE:
            print("  Minimum is %d. Please enter %d or more." % (MIN_PEOPLE, MIN_PEOPLE)); continue
        return n

PEOPLE     = ask_people()
# everything else scales in the same proportion as the original 500-person spec
HOUSEHOLDS = max(1, round(PEOPLE / 10))   # 50 households per 500 people
LIBRARY    = max(1, round(PEOPLE / 10))   # 50 doc-library items per 500
EVENTS     = max(1, round(PEOPLE / 10))   # 50 events per 500
SERIES     = max(1, round(PEOPLE / 50))   # 10 recurring series per 500
print("Generating SCDIF dataset for %d people  (households=%d, library=%d, events=%d, series=%d)..."
      % (PEOPLE, HOUSEHOLDS, LIBRARY, EVENTS, SERIES))
# start from a clean output tree so changing scale never leaves stale files
for d in (DATA, DOCS):
    if os.path.isdir(d):
        shutil.rmtree(d)

# ---------------------------------------------------------------- date window
# SCDIF activity dates run from the start of the 111th Congress to the end of
# the Congress before the current one. A Congress convenes on 3 January and
# expires on 2 January two years later, so the 111th began 2009-01-03 and the
# 118th ended 2025-01-02.
FIRST_CONGRESS = 111

def congress_start(n):
    return datetime.date(1787 + 2 * n, 1, 3)

def congress_end(n):
    return datetime.date(1789 + 2 * n, 1, 2)

def congress_on(d):
    """Which Congress is sitting on date `d`."""
    n = (d.year - 1787) // 2
    return n - 1 if d < congress_start(n) else n

def pick_through_congress():
    """--through-congress N pins the window; otherwise it follows today's date.

    Pinning matters for reproducibility: without it the generated dates shift
    every two years as a new Congress convenes, even though the RNG is seeded.
    """
    argv = sys.argv[1:]
    n = None
    if "--through-congress" in argv:
        i = argv.index("--through-congress")
        if i + 1 >= len(argv):
            sys.exit("--through-congress needs a number, e.g. --through-congress 118")
        try:
            n = int(argv[i + 1])
        except ValueError:
            sys.exit("--through-congress needs a whole number, got %r" % argv[i + 1])
        del argv[i:i + 2]
        sys.argv = [sys.argv[0]] + argv
    if n is None:
        n = congress_on(datetime.date.today()) - 1
    if n < FIRST_CONGRESS:
        sys.exit("--through-congress must be at least %d" % FIRST_CONGRESS)
    return n

THROUGH_CONGRESS = pick_through_congress()
WINDOW_START = congress_start(FIRST_CONGRESS)
WINDOW_END   = congress_end(THROUGH_CONGRESS)
WINDOW_DAYS  = (WINDOW_END - WINDOW_START).days
# Federal general elections fall in even years; used for 1H vote history.
ELECTION_YEARS = [y for y in range(WINDOW_START.year, WINDOW_END.year + 1) if y % 2 == 0]

def _fmt(d):
    return d.strftime("%Y%m%d")

def rdate(lo=0.0, hi=1.0):
    """A date inside the window, optionally confined to a slice of it.

    Slices replace the old hardcoded year ranges, so "created early, revised
    later, last used latest" survives a change of window.
    """
    a = int(WINDOW_DAYS * lo)
    b = int(WINDOW_DAYS * hi)
    return _fmt(WINDOW_START + datetime.timedelta(days=random.randint(a, max(a, b))))

def rdate_after(ymd, max_days=540):
    """A date at or after `ymd`, clamped to the end of the window."""
    d = datetime.datetime.strptime(ymd, "%Y%m%d").date()
    d = d + datetime.timedelta(days=random.randint(0, max_days))
    return _fmt(min(d, WINDOW_END))

def rbirth():
    """An adult date of birth: 18-95 years before the window closes."""
    age_days = random.randint(18 * 365, 95 * 365)
    return _fmt(WINDOW_END - datetime.timedelta(days=age_days))

def rregis():
    """Voter registration: any time from 40 years before the window to its end."""
    d = WINDOW_START - datetime.timedelta(days=40 * 365)
    return _fmt(d + datetime.timedelta(days=random.randint(0, (WINDOW_END - d).days)))

def rtime():
    return "%02d:%02d:%02d" % (random.randint(7, 19), random.randint(0, 59), random.randint(0, 59))

# ---------------------------------------------------------------- name & value pools
#
# Constituents are not homogeneous, so these pools span many naming traditions
# and include accented forms. Every value must survive the profile's charset --
# cp1252 for the published standard -- so accents are limited to that
# repertoire (Latin-1 plus the Windows additions). Names from traditions whose
# diacritics fall outside it appear in their common romanised form. The
# charset guard below enforces this at startup rather than at write time.

FIRST = """James Mary Robert Patricia John Jennifer Michael Linda David Elizabeth William Barbara
Richard Susan Joseph Jessica Thomas Sarah Charles Karen Christopher Nancy Daniel Lisa Matthew Betty
Anthony Margaret Mark Sandra Donald Ashley Steven Kimberly Paul Emily Andrew Donna Joshua Michelle
Kenneth Carol Kevin Amanda Brian Dorothy George Melissa Timothy Deborah Ronald Stephanie Jason Rebecca
Edward Sharon Jeffrey Laura Ryan Cynthia Jacob Kathleen Gary Amy Nicholas Angela Eric Shirley
Jonathan Anna Stephen Brenda Larry Pamela Justin Emma Scott Nicole Brandon Helen Benjamin Samantha
Samuel Katherine Gregory Christine Frank Debra Raymond Rachel Alexander Carolyn Patrick Janet Jack Maria
José Jesús Andrés Raúl Iván Martín Rubén Joaquín Ramón Tomás Sofía Lucía Mónica Inés Beatriz Núria
Ángel Álvaro Adrián Cristóbal Fátima Milagros Rocío Concepción Dolores Pilar Consuelo Guadalupe
Renée Chloé Amélie Céline Océane Élodie Émile Gaëlle Aimée Désirée François Frédéric Hélène Théo
Björn Søren Åsa Åke Ingrid Freya Anders Lars Nils Mette Signe Sigrún Þóra Ægir Ólafur Jón Guðrún
Müller-Klaus Jürgen Günther Kätchen Anneliese Wilhelm Matthias Heinrich Ursula Käthe
Giulia Alessandro Niccolò Chiara Matteo Francesca Lorenzo Beatrice Riccardo Emanuele
João Mário Inácio Vitória Antônio Luís Rosário
Omar Fatima Yusuf Layla Khalid Aisha Hassan Zainab Amira Tariq Nadia Rashid Samira Idris
Priya Arjun Ananya Rohan Meera Vikram Neha Sanjay Kavita Deepak Anjali Ravi Lakshmi Aditya
Wei Jing Ming Xiao Hiroshi Yuki Haruto Sakura Kenji Aiko Min-jun Seo-yeon Ji-woo Hyun-woo
Nguyen Thanh Linh Somchai Kanya Siti Budi Dewi Rizal
Kwame Amara Chidi Zanele Thabo Nia Kofi Folake Ade Adaeze Sipho Ngozi
Aviva Moshe Shira Yael Eitan Tamar Dov
Dimitrios Eleni Yiannis Athanasia Kostas Dmitri Svetlana Anastasia Nikolai Yelena
Darius Roya Cyrus Shirin Kian Leilani Kealoha Malosi Tuiasosopo
Ashkii Doli Nizhoni Yiska Chayton Winona""".split()

LAST = """Smith Johnson Williams Brown Jones Garcia Miller Davis Rodriguez Martinez Hernandez Lopez
Gonzalez Wilson Anderson Thomas Taylor Moore Jackson Martin Lee Perez Thompson White Harris Sanchez
Clark Ramirez Lewis Robinson Walker Young Allen King Wright Scott Torres Nguyen Hill Flores Green
Adams Nelson Baker Hall Rivera Campbell Mitchell Carter Roberts Gomez Phillips Evans Turner Diaz
Parker Cruz Edwards Collins Reyes Stewart Morris Morales Murphy Cook Rogers Gutierrez Ortiz Morgan
Cooper Peterson Bailey Reed Kelly Howard Ramos Kim Cox Ward Richardson Watson Brooks Chavez Wood
García Rodríguez Fernández Martínez Hernández Jiménez Gutiérrez Vásquez Núñez Peña Ibáñez Muñoz
Domínguez Rincón Aragón Bermúdez Camacho Valdés Zúñiga Cortés Sepúlveda
Gonçalves Conceição Assunção Simões Magalhães Camões
Dubois Lefèvre Mercier Rousseau Fauré Béranger Chevalier Gaudreau Thériault Côté Bélanger Gagné
Müller Schröder Käufer Löwenstein Weiß Bäcker Königsberg Dürr Höfler Schäfer
Rossi Esposito Ferrari Bianchi Colombo Marchetti Lombardi Barbieri Fontana Caputo
Lindström Öberg Åkerman Sjöberg Nyström Jørgensen Kjær Østergaard Bjørnson Þórsson Ólafsdóttir
Sigurðsson Guðmundsson Halldórsdóttir
O'Brien O'Connell McCarthy Ó Súilleabháin Ní Mháille Gallagher Donnelly Kavanagh
Kowalski Nowak Wojcik Zielinski Kaczmarek Novák Nováková Dvorák Šimunovic Žigic Vukovic Petrovic
Al-Rashid Al-Farsi Haddad Nasser Khalil Mansour Saleh Aziz Rahman Karim
Patel Sharma Reddy Chatterjee Iyer Krishnan Banerjee Desai Kapoor Chowdhury
Wang Li Zhang Liu Chen Yang Huang Tanaka Suzuki Yamamoto Watanabe Nakamura Park Choi Jung Kang
Tran Pham Hoang Vo Dang Ng Lim Tan Wijaya Santos Reyes Mendoza Bautista
Okafor Adebayo Mwangi Diallo Traoré Sesay Nkemelu Osei Mensah Dlamini Ndlovu
Cohen Levine Rosenberg Friedman Katz Shapiro
Papadopoulos Nikolaidis Georgiou Ivanov Petrov Volkov Sokolova Kuznetsov
Farahani Rezaei Tehrani Kealoha Kahananui Fonoti Tuilagi
Begay Yazzie Tsosie Nakai Whitehorse Redcloud Runningbear Lonetree""".split()

PREFIXES = ['Mr.','Ms.','Mrs.','Miss','Dr.','Prof.','Rev.','Hon.','The Honorable',
            'Sen.','Rep.','Gov.','Mayor','Judge','Capt.','Col.','Maj.','Lt.','Sgt.',
            'Sr.','Sra.','Srta.','M.','Mme.','Herr','Frau','','','','','','']
SUFFIXES = ['','','','','','Jr.','Sr.','II','III','IV','V','Esq.']
APPELLATIONS = ['','','','','MD','PhD','DDS','DVM','RN','CPA','JD','PE','LCSW','MBA','EdD','DO','RPh']

ORGS = ["American Medical Assn", "State Farm Bureau", "Veterans United", "Riverside Foundation",
        "Metro Chamber of Commerce", "Hartwell Industries", "Cumberland Energy Co", "Oak Ridge Labs",
        "Tennessee Hospital Assn", "Pioneer Manufacturing", "Greenfield Partners", "Summit Holdings",
        "Great Lakes Shipping Co", "Sierra Vista Growers Coop", "Puget Sound Fisheries Assn",
        "Rio Grande Water District", "Bayou Restoration Trust", "Front Range Technology Council",
        "Appalachian Trail Conservancy", "Midwest Grain Producers", "Coastal Wind Partners",
        "Desert Solar Collective", "Lakeshore Credit Union", "Ironbound Steel Works",
        "Blue Ridge Community Health", "Prairie States Insurance", "Harborview Medical Group",
        "National Small Farmers Alliance", "Border Trade Association", "Alaska Native Corporation",
        "Pacific Islander Cultural Center", "Rust Belt Workforce Institute", "Delta Levee Authority",
        "Mountain West Ranchers Assn", "Urban Transit Riders Union", "Heartland Food Bank"]

AGENCIES = ["Social Security Admin", "Dept of Veterans Affairs", "IRS", "USCIS",
            "Dept of Housing", "Medicare Services", "Passport Agency", "FEMA", "Small Business Admin",
            "Dept of Education", "Dept of Labor", "Dept of Agriculture", "Dept of Transportation",
            "Environmental Protection Agency", "National Park Service", "Bureau of Indian Affairs",
            "Army Corps of Engineers", "Customs and Border Protection", "Federal Aviation Admin",
            "Centers for Disease Control", "Bureau of Prisons", "Office of Personnel Management",
            "Railroad Retirement Board", "Federal Trade Commission", "Selective Service System",
            "Peace Corps", "US Postal Service", "Indian Health Service", "Bureau of Reclamation"]

# (city, state, zip5, county, congressional district)
CITIES = [("Memphis","TN","38103","Shelby","TN09"),("Nashville","TN","37203","Davidson","TN05"),
          ("Knoxville","TN","37902","Knox","TN02"),("Chattanooga","TN","37402","Hamilton","TN03"),
          ("Jackson","TN","38301","Madison","TN08"),("Franklin","TN","37064","Williamson","TN07"),
          ("Clarksville","TN","37040","Montgomery","TN07"),("Johnson City","TN","37601","Washington","TN01"),
          ("Birmingham","AL","35203","Jefferson","AL07"),("Anchorage","AK","99501","Anchorage","AK00"),
          ("Phoenix","AZ","85004","Maricopa","AZ03"),("Little Rock","AR","72201","Pulaski","AR02"),
          ("Fresno","CA","93721","Fresno","CA21"),("Oakland","CA","94612","Alameda","CA12"),
          ("San Diego","CA","92101","San Diego","CA50"),("Denver","CO","80202","Denver","CO01"),
          ("Hartford","CT","06103","Hartford","CT01"),("Wilmington","DE","19801","New Castle","DE00"),
          ("Washington","DC","20003","District of Columbia","DC98"),
          ("Tampa","FL","33602","Hillsborough","FL14"),("Miami","FL","33130","Miami-Dade","FL27"),
          ("Savannah","GA","31401","Chatham","GA01"),("Honolulu","HI","96813","Honolulu","HI01"),
          ("Boise","ID","83702","Ada","ID02"),("Chicago","IL","60604","Cook","IL07"),
          ("Peoria","IL","61602","Peoria","IL17"),("Indianapolis","IN","46204","Marion","IN07"),
          ("Des Moines","IA","50309","Polk","IA03"),("Wichita","KS","67202","Sedgwick","KS04"),
          ("Louisville","KY","40202","Jefferson","KY03"),("New Orleans","LA","70112","Orleans","LA02"),
          ("Portland","ME","04101","Cumberland","ME01"),("Baltimore","MD","21202","Baltimore City","MD07"),
          ("Worcester","MA","01608","Worcester","MA02"),("Detroit","MI","48226","Wayne","MI13"),
          ("Duluth","MN","55802","St. Louis","MN08"),("Jackson","MS","39201","Hinds","MS02"),
          ("Kansas City","MO","64106","Jackson","MO05"),("Billings","MT","59101","Yellowstone","MT02"),
          ("Omaha","NE","68102","Douglas","NE02"),("Reno","NV","89501","Washoe","NV02"),
          ("Manchester","NH","03101","Hillsborough","NH01"),("Newark","NJ","07102","Essex","NJ10"),
          ("Santa Fe","NM","87501","Santa Fe","NM03"),("Buffalo","NY","14202","Erie","NY26"),
          ("Bronx","NY","10451","Bronx","NY15"),("Charlotte","NC","28202","Mecklenburg","NC12"),
          ("Fargo","ND","58102","Cass","ND00"),("Cleveland","OH","44113","Cuyahoga","OH11"),
          ("Tulsa","OK","74103","Tulsa","OK01"),("Eugene","OR","97401","Lane","OR04"),
          ("Pittsburgh","PA","15222","Allegheny","PA18"),("Providence","RI","02903","Providence","RI01"),
          ("Charleston","SC","29401","Charleston","SC01"),("Rapid City","SD","57701","Pennington","SD00"),
          ("El Paso","TX","79901","El Paso","TX16"),("Houston","TX","77002","Harris","TX18"),
          ("Salt Lake City","UT","84111","Salt Lake","UT02"),("Burlington","VT","05401","Chittenden","VT00"),
          ("Richmond","VA","23219","Richmond City","VA04"),("Spokane","WA","99201","Spokane","WA05"),
          ("Charleston","WV","25301","Kanawha","WV01"),("Green Bay","WI","54301","Brown","WI08"),
          ("Cheyenne","WY","82001","Laramie","WY00"),("San Juan","PR","00901","San Juan","PR98"),
          ("Hagatna","GU","96910","Guam","GU98")]

# Overseas military mail. The "city" is the delivery designator (APO/FPO/DPO),
# the "state" is the region code, and there is no county or district.
MIL_CITIES = [("APO","AE","09021"),("APO","AE","09128"),("APO","AE","09354"),
              ("FPO","AE","09564"),("DPO","AE","09498"),
              ("APO","AA","34004"),("FPO","AA","34035"),("DPO","AA","34038"),
              ("APO","AP","96205"),("APO","AP","96319"),("FPO","AP","96601"),("DPO","AP","96522")]

STREETS = ["Sample St","Test Dr","Maple Ave","Oak Blvd","Cedar Ln","Main St","Elm Way","Park Pl",
           "River Rd","Hill Ct","Franklin Pike","Lakeshore Dr","Mission St","Prairie Ave",
           "Cypress Trace","Juniper Loop","Cascade Way","Harbor View Ter","Granite Ridge Rd",
           "Camino del Sol","Rue Laurier","Kalakaua Ave","Sequoia Cir","Bayou Blvd","Copper Mine Rd",
           "Wheat Field Ln","Old Mill Rd","Sunset Mesa Dr","Iron Bridge Way","Pemberton Sq"]

REGIONS = ["Capitol Office","Northern District","Southern District","Eastern District",
           "Western District","Central District","Coastal Region","Metro Region","Rural Region",
           "Mountain Region","Delta Region","Border Region","Tribal Liaison","Statewide"]

INTERESTS = ["Agriculture","Business - Small Business","Education - All","Energy - Alternative Energy",
             "Health - Hospitals","Immigration","Military - Veterans","Transportation - Safety","Seniors",
             "Environment - Conservation","Broadband Access","Childcare","Civil Rights","Disability Services",
             "Disaster Recovery","Economic Development","Energy - Oil and Gas","Fisheries","Foreign Policy",
             "Gun Policy","Higher Education","Housing - Affordable","Indian Affairs","Judiciary",
             "Labor - Unions","Manufacturing","Mental Health","Opioid Response","Public Lands",
             "Rural Health","Science and Research","Social Security","Tax Policy","Technology - AI",
             "Tourism","Trade","Tribal Sovereignty","Water Rights","Wildfire Response","Youth Programs"]

PERS_CODES = ["VIP","DOCTOR","MAYOR","POI","DONOR","VETERAN","OUTREACH DATABASE","NEWSLETTER",
              "CLERGY","EDUCATOR","FARMER","FIRST RESPONDER","JOURNALIST","LOCAL OFFICIAL","MILITARY FAMILY",
              "SMALL BUSINESS","STUDENT","TRIBAL LEADER","UNION MEMBER","VOLUNTEER","ACADEMY APPLICANT",
              "GOLD STAR FAMILY","DO NOT CONTACT","INTERPRETER NEEDED"]
WORK_CODES = ["VET","SOCSEC","IMMIGRATION","MEDICARE","IRS","PASSPORT","MILITARY","HOUSING","EDUCATION",
              "MEDICAID","STUDENTLOAN","DISABILITY","FEMA","SBA","USDA","LABOR","POSTAL","TRIBAL",
              "BANKRUPTCY","CHILDSUPPORT","UNEMPLOY","VISA","CUSTOMS","PARKS","RAILROAD","FAA"]
COM_CODES  = ["TAXES","GUNCTRL","HEALTHCARE","IMMIGRATION","BUDGET","VETERANS","ENVIRONMENT","EDUCATION",
              "FOREIGN","ABORTION","AGRICULTURE","BROADBAND","CHILDCARE","CLIMATE","CRIME","DEFENSE",
              "DRUGPRICE","ELECTIONS","ENERGY","HOUSING","INFRA","JUDICIARY","LABOR","MEDICARE",
              "MENTALHLTH","OPIOIDS","PRIVACY","SOCSEC","TARIFFS","TECH","TRADE","TRANSPORT","WATER"]
EVENT_CODES= ["TOWNHALL","FUNDRAISER","RIBBON","MEETING","TOUR","AWARD","ROUNDTABLE","LISTENING",
              "SITEVISIT","PRESSCONF","GRADUATION","PARADE","MEMORIAL","JOBFAIR","MOBILEOFFICE",
              "TELEPHONE","GROUNDBREAK","SWEARIN","BRIEFING","RECEPTION"]
DOC_CODES  = ["FORMLTR","NEWSLTR","TEMPLATE","BROCHURE","ROBOCALL","PRESSREL","EBLAST","POSTCARD",
              "CERTIFICATE","PROCLAMATION","SURVEY","INVITATION"]

WF_TYPES   = ["CASE","Outreach","Boy Scout","Flag Request","Tour Request","Academy Nomination",
              "Grant Request","PROJECT","GRANT","FLAG","TOUR","INVITE","APPROP","ACADEMY","INTERN",
              "Internship","Meeting Request","Appropriations Request","Congressional Art Competition",
              "Page Program","Casework Referral","Federal Job Inquiry","Presidential Greeting"]
WF_STATUS  = ["OPEN","CLOSED","CL.FAV","CL.UNFAV","PG.OP","PG.CL","INCOMPLETE","PENDING","ON HOLD",
              "AWAITING AGENCY","AWAITING CONSTITUENT","REFERRED","WITHDRAWN","NO NOMINATION",
              "NOM BY ANOTHER","CLOSED FAVORABLY","CLOSED UNFAVORABLY","DUPLICATE"]
COMM_TYPES = ["LETTER","EMAIL","PHONE","NEWSLETTER","VISIT","POST CARD","DMAIL","FAX","WEBFORM",
              "PETITION","SOCIAL MEDIA","TOWN HALL","VOICEMAIL","TEXT","IN PERSON","TELEGRAM"]
COMM_STAT  = ["P","RA","C","H","D","IP","FWD","NR"]

NOTE_TEXTS = ["Confirmed contact info.","Prefers email.","Repeat constituent.","Updated address.",
              "Requested Spanish-language reply.","Do not call before 10am.","Moved out of state.",
              "Referred to district office.","Asked to be removed from newsletter.",
              "Verified military address.","Hard of hearing - written reply preferred.",
              "Constituent is a minor; parent is the contact.","Address undeliverable, mail returned.",
              "Prefers large-print correspondence.","Second household member also wrote in."]
ACTION_TEXTS = ["Opened workflow.","Contacted agency.","Awaiting response.","Closed with resolution.",
                "Constituent updated.","Privacy release received.","Agency acknowledged inquiry.",
                "Escalated to regional director.","Second follow-up sent.","Constituent unreachable.",
                "Casework transferred between offices.","Resolved in constituent's favor.",
                "Agency declined; constituent notified.","Referred to state ombudsman."]
COMM_NOTES = ["Logged incoming.","Drafted response.","Sent reply.","Batched with newsletter.",
              "Duplicate of earlier message.","Auto-acknowledgment sent.","Routed to legislative staff.",
              "Flagged for the Senator's review.","Translated before routing."]
WF_DESCRIPTIONS = ["Veteran benefits inquiry","Immigration problem","Tax assistance","Tour request for DC",
                   "Academy nomination","Grant application support","Flag request","Passport expedite",
                   "Social Security overpayment","Medicare enrollment issue","Disaster assistance appeal",
                   "Student loan discharge","Small business loan question","Federal hiring inquiry",
                   "VA disability rating appeal","Missing tax refund","Visa interview scheduling",
                   "Military records correction","Postal service complaint","Tribal land trust question"]
DOC_TITLES = ["Veterans Benefits Reply","Tax Inquiry Response","Immigration Status Letter",
              "Thank You - Constituent","Newsletter - Monthly","Appropriations Request",
              "Casework Follow-up","Tour Confirmation","Flag Request Acknowledgment",
              "Healthcare Policy Letter","Academy Nomination Packet","Disaster Assistance Guide",
              "Small Business Resource List","Condolence Letter","Congratulations - Milestone",
              "Town Hall Invitation","Privacy Release Form","Agency Referral Cover Letter",
              "Internship Offer","Grant Award Notification"]
EVENT_TITLES = ["Town hall","Ribbon cutting","Constituent meeting","Veterans event","Award ceremony",
                "Office tour","Listening session","Mobile office hours","Job fair","Site visit",
                "Roundtable with growers","School assembly","Memorial dedication","Groundbreaking",
                "Chamber breakfast","Tribal council briefing","Disaster response briefing"]
LOCATIONS = ["DC office","State office","Community Center","County Library","Union Hall","City Hall",
             "Fairgrounds","VFW Post","Tribal Community Building","Regional Airport","University Union",
             "Hospital Conference Room","Virtual - Teleconference","Senior Center","Fire Station 4"]
FILLIN_NAMES = ["Greeting","ConstituentName","Subject","ClosingDate","AgencyName","CaseNumber",
                "DistrictOffice","StaffContact","AppointmentDate","BillNumber"]
FILLIN_DATA = ["Dear Constituent","Your inquiry","October 2024","Department of Veterans Affairs",
               "CASE-88231","Nashville District Office","Constituent Services","S. 1234"]
TIMEZONES = ["EST","CST","MST","PST","AKST","HST","EDT","CDT","MDT","PDT"]
LANGUAGES = ["English","Spanish","Vietnamese","Chinese","Tagalog","Arabic","French","Korean",
             "Russian","Haitian Creole","Portuguese","Somali","Hmong","Navajo","ASL"]
RACES = ["White","Black","Asian","Hispanic","American Indian","Pacific Islander","Two or More","Other",""]
ETHNICITIES = ["","Hispanic","Non-Hispanic"]
MARITAL = ["Single","Married","Non-Tradit","Divorced","Widowed",""]
DELIVERABILITY = ["D","D","D","D","P","U",""]
POSITIONS = ["PRO","CON","NEUTRAL","NONE"]
RESPONSE_TYPES = ["imail","usmail","email","letter","phone","none"]
GROUP_NAMES = ["","","","Batch-A","Batch-B","Newsletter-Q1","Newsletter-Q2","Petition-Drive",
               "Town Hall RSVP","Academy Applicants"]
PARTY_ROLES = ["Agency","Co-signer","Referral","Advocate","Attorney","Caseworker","Family Member",
               "Power of Attorney","Interpreter","Guardian"]
DOC_NOTES = ["Reviewed and approved for current cycle.","Superseded by a newer version.",
             "Legal review complete.","Retired from active use.","Translated into Spanish.",
             "Approved by the Chief of Staff.","Pending final signature."]
HH_NOTES = ["Household prefers consolidated mailings.","Two members share one address.",
            "Do not merge with the neighbouring household.","Seasonal address - winters out of state.",
            "Primary contact is the adult child.","Household requested a single newsletter copy."]
EVENT_NOTES = ["Recurring series notes.","Event logistics confirmed.","Venue changed - see attachment.",
               "Press pool confirmed.","Accessibility accommodations arranged.",
               "Rescheduled from the previous month.","Cancelled due to weather.",
               "Interpreter booked.","Security detail notified."]
ATTACH_TEXTS = ["Scanned correspondence","Supporting document","Privacy release","Agency response",
                "Photo ID (redacted)","Service record extract","Medical summary","Award citation"]

def random_address(org=''):
    """One address, occasionally an overseas military one.

    Military mail has no county or congressional district and uses a unit/box
    line instead of a street, so it exercises paths that civilian rows never do.
    """
    if random.random() < 0.04:
        city, state, zipc = random.choice(MIL_CITIES)
        line1 = random.choice([
            "PSC %d Box %d" % (random.randint(1, 999), random.randint(100, 9999)),
            "Unit %d Box %d" % (random.randint(1000, 9999), random.randint(100, 9999)),
            "CMR %d Box %d" % (random.randint(400, 499), random.randint(100, 9999)),
        ])
        return {'line1': line1, 'line2': '', 'city': city, 'state': state,
                'zip': zipc, 'county': '', 'district': '', 'military': True}
    city, state, zipc, county, dist = random.choice(CITIES)
    return {
        'line1': "%d %s" % (random.randint(100, 9999), random.choice(STREETS)),
        'line2': random.choice(['', '', 'Apt %d' % random.randint(1, 400),
                                'Suite %d' % random.randint(1, 50),
                                'Unit %s' % random.choice('ABCDEF'),
                                'PO Box %d' % random.randint(10, 9999)]),
        'city': city, 'state': state,
        'zip': zipc + ('-%04d' % random.randint(0, 9999) if random.random() < 0.5 else ''),
        'county': county, 'district': dist, 'military': False,
    }

# ---------------------------------------------------------------- charset guard
# Catch an unencodable pool value here, naming it, rather than letting the
# strict writer fail thousands of records later with only a byte offset.
def _check_pools():
    pools = {'FIRST': FIRST, 'LAST': LAST, 'PREFIXES': PREFIXES, 'SUFFIXES': SUFFIXES,
             'APPELLATIONS': APPELLATIONS, 'ORGS': ORGS, 'AGENCIES': AGENCIES,
             'STREETS': STREETS, 'REGIONS': REGIONS, 'INTERESTS': INTERESTS,
             'PERS_CODES': PERS_CODES, 'WORK_CODES': WORK_CODES, 'COM_CODES': COM_CODES,
             'EVENT_CODES': EVENT_CODES, 'DOC_CODES': DOC_CODES, 'WF_TYPES': WF_TYPES,
             'WF_STATUS': WF_STATUS, 'COMM_TYPES': COMM_TYPES, 'COMM_STAT': COMM_STAT,
             'NOTE_TEXTS': NOTE_TEXTS, 'ACTION_TEXTS': ACTION_TEXTS, 'COMM_NOTES': COMM_NOTES,
             'WF_DESCRIPTIONS': WF_DESCRIPTIONS, 'DOC_TITLES': DOC_TITLES,
             'EVENT_TITLES': EVENT_TITLES, 'LOCATIONS': LOCATIONS, 'FILLIN_NAMES': FILLIN_NAMES,
             'FILLIN_DATA': FILLIN_DATA, 'TIMEZONES': TIMEZONES, 'LANGUAGES': LANGUAGES,
             'RACES': RACES, 'MARITAL': MARITAL, 'PARTY_ROLES': PARTY_ROLES,
             'ATTACH_TEXTS': ATTACH_TEXTS, 'DOC_NOTES': DOC_NOTES, 'HH_NOTES': HH_NOTES,
             'EVENT_NOTES': EVENT_NOTES, 'RESPONSE_TYPES': RESPONSE_TYPES,
             'POSITIONS': POSITIONS, 'ETHNICITIES': ETHNICITIES, 'DELIVERABILITY': DELIVERABILITY, 'GROUP_NAMES': GROUP_NAMES}
    cs = PROFILE.get("serialization", {}).get("charset", "cp1252")
    bad = []
    for pool_name, values in pools.items():
        for v in values:
            try:
                str(v).encode(cs)
            except UnicodeEncodeError:
                bad.append("%s: %r" % (pool_name, v))
    for tup in CITIES:
        for v in tup:
            try:
                v.encode(cs)
            except UnicodeEncodeError:
                bad.append("CITIES: %r" % v)
    if bad:
        sys.exit("These sample values cannot be encoded as %s (the profile's charset):\n  %s\n"
                 "Either replace them or set a wider [serialization] charset."
                 % (cs, "\n  ".join(bad)))
_check_pools()

# ---------------------------------------------------------------- document templates
DOCX_CT = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>'
DOCX_RELS = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>'
# A .docx is itself a zip, and zipfile stamps the CURRENT time into every entry
# unless told otherwise. That made each run emit byte-different .docx files with
# identical content -- so a seeded run was not actually reproducible, and every
# publish rewrote megabytes of binary for no reason. Pin the stamp instead.
DOCX_EPOCH = (2016, 11, 1, 0, 0, 0)   # the format's own "Version 4 11/1/2016"

def make_docx(text):
    buf = io.BytesIO()
    z = zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED)
    for name, body in (
            ('[Content_Types].xml', DOCX_CT),
            ('_rels/.rels', DOCX_RELS),
            ('word/document.xml',
             '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
             '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
             '<w:body><w:p><w:r><w:t>%s</w:t></w:r></w:p></w:body></w:document>' % text)):
        info = zipfile.ZipInfo(name, date_time=DOCX_EPOCH)
        info.compress_type = zipfile.ZIP_DEFLATED
        z.writestr(info, body)
    z.close()
    return buf.getvalue()
def make_pdf(text):
    objs = ["<</Type/Catalog/Pages 2 0 R>>",
            "<</Type/Pages/Kids[3 0 R]/Count 1>>",
            "<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Resources<</Font<</F1 5 0 R>>>>/Contents 4 0 R>>",
            None,
            "<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    stream = "BT /F1 24 Tf 72 700 Td (%s) Tj ET" % text
    objs[3] = "<</Length %d>>\nstream\n%s\nendstream" % (len(stream), stream)
    out = "%PDF-1.4\n"; offs = []
    for i, o in enumerate(objs, 1):
        offs.append(len(out.encode('latin-1')))
        out += "%d 0 obj\n%s\nendobj\n" % (i, o)
    xref = len(out.encode('latin-1'))
    out += "xref\n0 %d\n0000000000 65535 f \n" % (len(objs)+1)
    for off in offs: out += "%010d 00000 n \n" % off
    out += "trailer\n<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (len(objs)+1, xref)
    return out.encode('latin-1')

DOC_BYTES = {'txt': b"Test document txt", 'docx': make_docx("Test document docx"), 'pdf': make_pdf("Test document pdf")}
_doc_count = [0]
def write_doc(sub, name, ext):
    """Write a copy of the <ext> template at documents/<sub>/<name>.<ext>; return its relative path."""
    folder = os.path.join(DOCS, sub); os.makedirs(folder, exist_ok=True)
    fn = "%s.%s" % (name, ext)
    with open(os.path.join(folder, fn), 'wb') as f:
        f.write(DOC_BYTES[ext])
    _doc_count[0] += 1
    return "..\\documents\\%s\\%s" % (sub, fn)

# ---------------------------------------------------------------- ID allocators
class Seq:
    def __init__(s, start): s.n = start
    def __call__(s): s.n += 1; return s.n
pid_seq   = Seq(100000)
comm_seq  = Seq(5000000)
wf_seq    = Seq(10000)
hh_seq    = Seq(200000)
doc_seq   = Seq(300000)
event_seq = Seq(400000)
rec_seq   = Seq(500000)

# ---------------------------------------------------------------- role synthesis
# Fills any field this script does not explicitly supply. This is what makes a
# vendor's extra columns cost zero code here: declare the field in a profile
# with a role, and values appear.
_synth_n = [0]

def _pattern(p):
    """'A' -> letter, '#' -> digit, anything else literal. 'SD##' -> 'SD07'."""
    out = []
    for ch in p:
        if ch == 'A':   out.append(random.choice("ABCDEFGHIJKLMNOPQRSTUVWXYZ"))
        elif ch == '#': out.append(str(random.randint(0, 9)))
        else:           out.append(ch)
    return ''.join(out)

def _code_pool(ctype):
    pool = {'PERS': PERS_CODES, 'WORK': WORK_CODES, 'COM': COM_CODES,
            'EVENT': EVENT_CODES, 'DOC': DOC_CODES, 'STAFF': STAFF}.get(ctype)
    return pool if pool else None

def synth(code, f, so_far):
    """Produce a plausible value for one unsupplied field, from its role."""
    role = f.get("role")
    _synth_n[0] += 1
    n = _synth_n[0]

    if role == "literal":
        return f.get("value", code)
    if role in ("unused", "path", "vpath"):
        return ''
    if role == "pk":
        # The orchestration always supplies keys; inventing one here would
        # break the referential integrity everything else depends on.
        return ''
    if role == "ref":
        return ''                      # likewise -- a fabricated ID resolves to nothing
    if role == "staff":
        return random.choice(STAFF) if STAFF else ''
    if role == "code":
        ctype = f.get("code_type") or so_far.get(f.get("code_type_from", ""), "")
        pool = _code_pool(ctype)
        if pool:
            return random.choice(pool)
        return ("%s%03d" % (ctype[:4].upper(), n % 1000)) if ctype else ''
    if role == "date":
        return rdate()
    if role == "time":
        return rtime()
    if role == "flag":
        return random.choice(['', '', 'Y'])
    if role == "enum":
        vals = f.get("values")
        return random.choice(vals) if vals else ''
    if role == "int":
        return str(random.randint(1, 99))
    if role == "id":
        return _pattern(f["pattern"]) if f.get("pattern") else "ID%06d" % n
    # text
    sample = f.get("sample")
    if sample:
        return random.choice(sample)
    return "%s %04d" % (f["name"], n % 10000)

# ---------------------------------------------------------------- 8A code table (staff + code pools)
STAFF = []
for i in range(25):
    uid = 101 + i
    nm = "%s %s" % (random.choice(FIRST), random.choice(LAST))
    STAFF.append(str(uid))
    emit('8A', {'Code Type': 'STAFF', 'Code': uid, 'Code Description': nm,
                'Inactive Flag': '', 'User ID': ''})
def emit_codes(ctype, codes):
    for c in codes:
        emit('8A', {'Code Type': ctype, 'Code': c, 'Code Description': c.title(),
                    'Inactive Flag': '', 'User ID': ''})
emit_codes('PERS', PERS_CODES)
emit_codes('WORK', WORK_CODES)
emit_codes('COM',  COM_CODES)
emit_codes('EVENT',EVENT_CODES)
emit_codes('DOC',  DOC_CODES)
staff = lambda: random.choice(STAFF)

# ---------------------------------------------------------------- 6A document library (build first; comms reference it)
library = []   # list of doc IDs
for i in range(LIBRARY):
    did = doc_seq()
    path = write_doc("formletters", str(did), "docx")
    disp = random.choice(DOC_TITLES) + " v%d" % random.randint(1,3)
    created  = rdate(0.0, 0.5)
    revised  = rdate_after(created)
    lastused = rdate_after(revised)
    emit('6A', {'Document ID': did, 'Version': 1, 'Document Grouping ID': did,
                'Document Type': 'FORM', 'Document Display Name': disp,
                'Document Description': 'Standard office form letter.', 'Document Name': path,
                'Created By': staff(), 'Revised By': staff(),
                'Approved By': random.choice(['', staff()]),
                'Creation Date': created, 'Revision Date': revised,
                'Last Used Date': lastused,
                'Status': random.choice(['Approved','Approved','Draft']),
                'Inactive Flag': random.choice(['','','Y']),
                'Virtual Directory': "\\Form Letters\\"+random.choice(["Casework","Outreach","Appropriations"])})
    library.append(did)
    # 6B fill-ins
    for fn_ in random.sample(FILLIN_NAMES, random.randint(0,4)):
        emit('6B', {'Document ID': did, 'Fill-in Field Name': fn_, 'Field Label': fn_})
    # 6C codes (documented order: CodeType, then Code)
    for _ in range(random.randint(0,2)):
        ct = random.choice(['WORK','COM','DOC'])
        code = random.choice({'WORK':WORK_CODES,'COM':COM_CODES,'DOC':DOC_CODES}[ct])
        emit('6C', {'Document ID': did, 'Code Type': ct, 'Code': code})
    # 6D attachment (real file)
    if random.random() < 0.3:
        ap = write_doc("fomletter_ima", "%d_a" % did, random.choice(['pdf','docx']))
        # Named fields, so the Text/flag columns can no longer slide out of
        # position the way they did when this was a positional call.
        emit('6D', {'Document ID': did, 'Document Name': ap, 'User ID': staff(),
                    'Attached Date': rdate(), 'Text': random.choice(ATTACH_TEXTS),
                    'Form Letter Attachment Flag': random.choice(['','Y']),
                    'File Name': os.path.basename(ap)})
    # 6E note
    if random.random() < 0.3:
        emit('6E', {'Document ID': did, '6E Sequence Number': '',
                    'Text': random.choice(DOC_NOTES),
                    'Date': rdate(), 'Time': rtime(), 'User ID': staff()})
    # 6F owner
    emit('6F', {'Document ID': did, 'Owned By': staff()})

# ---------------------------------------------------------------- people (1A + satellites)
people = []        # list of dicts {id,type,addr_ids,workflows:[],is_constituent}
agency_people = [] # person ids usable as 3E parties
for i in range(PEOPLE):
    pid = pid_seq()
    r = random.random()
    if   r < 0.86: ptype = 'CS'
    elif r < 0.92: ptype = 'OR'
    elif r < 0.96: ptype = 'AG'
    elif r < 0.98: ptype = 'PRESS'
    else:          ptype = 'USER'
    first = random.choice(FIRST); last = random.choice(LAST)
    org = ''
    if ptype in ('OR','AG'):
        org = random.choice(AGENCIES if ptype=='AG' else ORGS)
        agency_people.append(pid)
    prefix = random.choice(PREFIXES)
    sal = ("%s %s" % (prefix, last)).strip() if prefix else first
    dob = rbirth() if (ptype=='CS' and random.random()<0.5) else ''
    emit('1A', {'Person ID': pid, 'Person Type': ptype, 'Prefix': prefix,
                'First Name': first,
                'Middle Name': random.choice(['', random.choice(FIRST)[0]+'.']),
                'Last Name': last,
                'Suffix': random.choice(SUFFIXES),
                'Appellation': random.choice(APPELLATIONS),
                'Organization Name': org, 'Salutation': sal, 'Date of Birth': dob,
                'No Mail Flag': random.choice(['','','','Y']),
                'Deceased Flag': random.choice(['','','','','Y']),
                "Spouse's Name": random.choice(['', "%s %s" % (random.choice(FIRST), last)]) if ptype=='CS' else '',
                'Email Flag': random.choice(['','','Y'])})
    # 1B addresses
    addr_ids = []
    for a in range(random.randint(1,2)):
        aid = pid * 10 + a
        addr_ids.append(aid)
        ad = random_address()
        if ad['military']:
            atype = random.choice(['HO','HO','IN'])
        else:
            atype = 'BU' if (ptype in ('OR','AG') and a==0) else random.choice(['HO','HO','BU'])
        emit('1B', {'Person ID': pid, 'Address ID': aid, 'Address Type': atype,
                    'Primary Flag': 'Y' if a==0 else '',
                    'Default Address Flag': 'Y' if a==0 else '',
                    'Title': 'CEO' if atype=='BU' and random.random()<0.3 else '',
                    'Organization Name': org if atype=='BU' else '',
                    'Address line 1': ad['line1'], 'Address line 2': ad['line2'],
                    'Address line 3': '', 'Address line 4': '',
                    'City': ad['city'], 'State Code': ad['state'], 'Zip Code': ad['zip'],
                    'Carrier Route': '' if ad['military'] else 'R%03d'%random.randint(1,40),
                    'County': ad['county'], 'Country': 'USA', 'District': ad['district'],
                    'Precinct': '' if ad['military'] else random.choice(['','P%03d'%random.randint(1,200)]),
                    'No Mail Flag': random.choice(['','Y']) if random.random()<0.05 else '',
                    'Deliverability': random.choice(DELIVERABILITY)})
    # 1C person codes
    for c in random.sample(PERS_CODES, random.randint(0,3)):
        emit('1C', {'Person ID': pid, 'Person Code Type': 'PERS', 'Code': c})
    # 1E phones/emails
    emit('1E', {'Person ID': pid, 'Person Phone or email Type': 'EMAIL',
                'Phone Number, Email , or URL': "%s.%s@testemail.com" % (first.lower(), last.lower()),
                'Primary Flag': 'Y', 'Invalid Flag': ''})
    for t in random.sample(['HOME','CELL','WORK','FAX'], random.randint(1,3)):
        emit('1E', {'Person ID': pid, 'Person Phone or email Type': t,
                    'Phone Number, Email , or URL': "(%03d) %03d-%04d" % (
                        random.randint(200,989), random.randint(200,999), random.randint(0,9999)),
                    'Primary Flag': random.choice(['Y','']), 'Invalid Flag': ''})
    # 1D notes
    for _ in range(random.randint(0,2)):
        emit('1D', {'Person ID': pid, '1D Sequence Number': '',
                    'Text': random.choice(NOTE_TEXTS),
                    'Date': rdate(), 'Time': rtime(), 'User ID': staff()})
    # 1F attachment (real file)
    if random.random() < 0.25:
        ap = write_doc("objects", "p%d_att" % pid, random.choice(['pdf','txt','docx']))
        emit('1F', {'Person ID': pid, 'Document Name': ap, 'Document ID': '',
                    'User ID': staff(), 'Attached Date': rdate(),
                    'Text': random.choice(ATTACH_TEXTS), 'File name': os.path.basename(ap)})
    # 1G demographics + 1H vote history (constituents only)
    if ptype == 'CS' and random.random() < 0.6:
        emit('1G', {'Constituent ID': pid, 'Provider': 'VoterFile',
                    'Provider ID': "VF%07d"%random.randint(0,9999999),
                    'Voter ID': "%09d"%random.randint(0,10**9),
                    'Last Updated': rdate(0.8,1.0), 'Regis Date': rregis(),
                    'Absentee Voter': random.choice(['','Y']),
                    'Marital Status': random.choice(MARITAL),
                    'Have Child': random.choice(['Y','N']),
                    'Home Owner': random.choice(['Y','N']),
                    'Business Owner': random.choice(['Y','N']),
                    'Race': random.choice(RACES),
                    'Ethnicity': random.choice(ETHNICITIES),
                    'Language': random.choice(LANGUAGES), 'Education': str(random.randint(8,20)),
                    'School Dist': 'SD%02d'%random.randint(1,40),
                    'State House Dist': 'HD%02d'%random.randint(1,99),
                    'State Senate Dist': 'SS%02d'%random.randint(1,33),
                    'Ward': str(random.randint(1,12)), 'Township': '', 'Borough': '',
                    'Precinct': 'P%03d'%random.randint(1,200),
                    'Birthyear': str(random.randint(1945,2000))})
        for _ in range(random.randint(0,3)):
            emit('1H', {'Constituent ID': pid,
                        'Election Year': str(random.choice(ELECTION_YEARS)),
                        'Election Type': random.choice(['P','G','PP'])})
    people.append({'id':pid,'type':ptype,'addr':addr_ids,'wf':[],'cs':ptype=='CS'})

# ---------------------------------------------------------------- workflows (3A + satellites)
for p in people:
    nwf = random.randint(2,5)
    case_wfs = []
    for _ in range(nwf):
        wid = wf_seq(); wtype = random.choice(WF_TYPES)
        sd = rdate(); ed = '' if random.random()<0.4 else rdate_after(sd)
        status = random.choice(WF_STATUS)
        emit('3A', {'Person ID': p['id'], 'Workflow ID': wid, 'Workflow Type': wtype,
                    'User ID': staff(), 'Start Date': sd, 'End Date': ed,
                    'Reminder date': '' if random.random()<0.7 else rdate(),
                    'Update Date': rdate(),
                    'Workflow Description': random.choice(WF_DESCRIPTIONS),
                    'Status*': status})
        p['wf'].append(wid)
        if wtype == 'CASE': case_wfs.append(wid)
        # 3B codes
        for c in random.sample(WORK_CODES, random.randint(0,2)):
            emit('3B', {'Person ID': p['id'], 'Workflow ID': wid, 'Workflow Code': c})
        # 3D action history
        for _ in range(random.randint(1,3)):
            emit('3D', {'Person ID': p['id'], 'Workflow ID': wid, '3D Sequence Number': '',
                        'Text': random.choice(ACTION_TEXTS),
                        'Date': rdate(), 'Time': rtime(), 'User ID': staff()})
        # 3E parties (agencies)
        if agency_people and random.random() < 0.5:
            emit('3E', {'Person ID': p['id'], 'Workflow ID': wid,
                        'Party ID': random.choice(agency_people),
                        'Role': random.choice(PARTY_ROLES)})
        # 3F attachment
        if random.random() < 0.3:
            if random.random() < 0.5 and library:
                emit('3F', {'Person ID': p['id'], 'Workflow ID': wid, 'Document Name': '',
                            'Document ID': random.choice(library), 'User ID': staff(),
                            'Attached Date': rdate(), 'Text': random.choice(ATTACH_TEXTS),
                            'File Name': ''})
            else:
                ap = write_doc("objects","wf%d"%wid, random.choice(['pdf','txt']))
                emit('3F', {'Person ID': p['id'], 'Workflow ID': wid, 'Document Name': ap,
                            'Document ID': '', 'User ID': staff(), 'Attached Date': rdate(),
                            'Text': random.choice(ATTACH_TEXTS), 'File Name': os.path.basename(ap)})
        # 3L type-specific fields
        extra = {
            'CASE': [('govern',random.choice(['Yes','No'])),('OpenStatus',random.choice(['Active','Pending'])),
                     ('Region',random.choice(REGIONS)),('SS #',''),('ID #',str(random.randint(10000,99999)))],
            'Outreach': [('interest1',random.choice(INTERESTS)),('interest2',random.choice(INTERESTS)),
                         ('Region',random.choice(REGIONS)),('offcont',staff())],
            'Boy Scout': [('OpenStatus',random.choice(['Active','Pending'])),('Region',random.choice(REGIONS)),
                          ('trplead',"%s %s"%(random.choice(FIRST),random.choice(LAST))),
                          ('trpnum',str(random.randint(1,500)))],
        }.get(wtype, [])
        for fn_, val in extra:
            emit('3L', {'Person ID': p['id'], 'Workflow ID': wid, 'Workflow Type': wtype,
                        'Field Name': fn_, 'Field Value': val})
    # 3G casework relationships (parent/child among this person's CASE workflows)
    if len(case_wfs) >= 2:
        parent = case_wfs[0]
        for child in case_wfs[1:]:
            if random.random() < 0.6:
                emit('3G', {'Constituent ID': p['id'], 'Casework ID': child,
                            'Parent Casework ID': parent, 'Create Date': rdate()})

# ---------------------------------------------------------------- communications (2A + satellites)
for p in people:
    for _ in range(random.randint(12,18)):
        cid = comm_seq()
        linked = p['wf'] and random.random() < 0.3
        wid = random.choice(p['wf']) if linked else ''
        ctype = random.choice(COMM_TYPES)
        status = random.choice(COMM_STAT)
        din = rdate(); dout = din if status=='C' else ('' if random.random()<0.4 else rdate_after(din))
        aid = random.choice(p['addr']) if p['addr'] else ''
        emit('2A', {'Person ID': p['id'], 'Communication ID': cid, 'Workflow ID': wid,
                    'Workflow Person ID': p['id'] if linked else '',
                    'Communication Type': ctype, 'User ID': staff(),
                    'Approved By': random.choice(['', staff()]), 'Status*': status,
                    'Date In': din, 'Date Out': dout,
                    'Reminder date': '' if random.random()<0.7 else rdate(),
                    'Update Date': rdate(),
                    'Response Type': random.choice(RESPONSE_TYPES),
                    'Address ID': aid,
                    'Email Address': "%d@testemail.com"%p['id'] if ctype=='EMAIL' else '',
                    'Household Flag': '', 'Household ID': '',
                    'Group Name': random.choice(GROUP_NAMES),
                    'Salutation': 'Constituent'})
        # 2B codes
        for c in random.sample(COM_CODES, random.randint(1,2)):
            emit('2B', {'Person ID': p['id'], 'Communication ID': cid,
                        'Communication Code': c,
                        'Position': random.choice(POSITIONS)})
        # 2C documents: outgoing -> library by Document ID; incoming -> real file
        if random.random() < 0.5 and library:
            emit('2C', {'Person ID': p['id'], 'Communication ID': cid,
                        'Document Type': 'OUTGOING', 'Communication Document Name': '',
                        'Communication Document ID': random.choice(library),
                        'File Location': '', 'File Name': ''})
        else:
            sub = random.choice(['objects','imail','indivletters'])
            ext = {'objects':'pdf','imail':'txt','indivletters':'docx'}[sub]
            dp = write_doc(sub, "%d_in"%cid, ext)
            emit('2C', {'Person ID': p['id'], 'Communication ID': cid,
                        'Document Type': 'INCOMING', 'Communication Document Name': dp,
                        'Communication Document ID': '', 'File Location': '',
                        'File Name': os.path.basename(dp)})
        # 2D note
        if random.random() < 0.3:
            emit('2D', {'Person ID': p['id'], 'Communication ID': cid,
                        '2D Sequence Number': '',
                        'Text': random.choice(COMM_NOTES),
                        'Date': rdate(), 'Time': rtime(), 'User ID': staff()})
        # 2E fill-ins (for outgoing form letters)
        if random.random() < 0.2:
            for fn_ in random.sample(FILLIN_NAMES, random.randint(1,3)):
                emit('2E', {'Person ID': p['id'], 'Communication ID': cid,
                            'Fill-in Field Name': fn_,
                            'Fill-in Data': random.choice(FILLIN_DATA)})

# ---------------------------------------------------------------- households (5A + satellites)
cs_people = [p['id'] for p in people if p['cs']]
random.shuffle(cs_people)
assigned = set()
idx = 0
for _ in range(HOUSEHOLDS):
    hid = hh_seq()
    fam = random.choice(LAST)
    emit('5A', {'Household ID': hid, 'Household Name': "The %s Family"%fam,
                'Household Salutation': "%s Family"%fam})
    members = []
    for m in range(random.randint(1,5)):
        if idx >= len(cs_people): break
        members.append(cs_people[idx]); assigned.add(cs_people[idx]); idx += 1
    for j, mid in enumerate(members):
        emit('5B', {'Household ID': hid, 'Person ID': mid,
                    'Primary Contact Flag': 'Y' if j==0 else ''})
    if random.random() < 0.3:
        ap = write_doc("objects","hh%d"%hid, random.choice(['pdf','docx']))
        emit('5C', {'Household ID': hid, 'Document Name': ap, 'Document ID': '',
                    'User ID': staff(), 'Attached Date': rdate(),
                    'Text': random.choice(ATTACH_TEXTS), 'File Name': os.path.basename(ap)})
    if random.random() < 0.3:
        emit('5D', {'Household ID': hid, '5D Sequence Number': '',
                    'Text': random.choice(HH_NOTES),
                    'Date': rdate(), 'Time': rtime(), 'User ID': staff()})
# (people not in `assigned` remain unaffiliated -- intentionally many)

# ---------------------------------------------------------------- schedule: recurring series (7H + adjuncts) then events (7A + satellites)
all_wf = [w for p in people for w in p['wf']]
series = []
for _ in range(SERIES):
    rid = rec_seq()
    rtype = random.choice(['DAILY','WEEKLY','MONTHLY','YEARLY'])
    interval = {'DAILY':random.choice(['1','weekdays']),
                'WEEKLY':random.choice(['1-monday','2-friday']),
                'MONTHLY':random.choice(['1-1-day','3-15-day','1-1-tuesday']),
                'YEARLY':random.choice(['1-9-day-may','1-last-day-january'])}[rtype]
    ss = rdate(0.55, 0.8)
    emit('7H', {'Recurrence ID': rid, 'Start Series Date': ss,
                'End Series Date': rdate_after(ss, 900), 'Recurrence Type': rtype,
                'Recurrence Interval': interval})
    ad = random_address()
    # 7I's three "Not used" slots are the positional placeholders for 7A's
    # Recurrence ID / Start Date / End Date; the profile gives them the
    # `unused` role, so they need no value here.
    emit('7I', {'Recurrence ID': rid,
                'Event Description': "Recurring %s meeting"%rtype.lower(),
                'Contact': "%s %s"%(random.choice(FIRST),random.choice(LAST)),
                'County': ad['county'], 'Organization': random.choice(ORGS),
                'Start Time': rtime(), 'End Time': rtime(),
                'Time Zone': random.choice(TIMEZONES),
                'Location': random.choice(LOCATIONS),
                'Status': random.choice(['Approved','Pending']),
                'Private Flag': random.choice(['','Y']),
                'Scheduled Date': rdate(), 'Scheduled by': staff(),
                'Revision Date': rdate(), 'Revised By': staff(),
                'Address line 1': ad['line1'], 'Address line 2': ad['line2'],
                'Address line 3': '', 'Address line 4': '',
                'City': ad['city'], 'State Code': ad['state'], 'Zip Code': ad['zip'],
                'Country': 'USA'})
    for c in random.sample(EVENT_CODES, random.randint(0,3)):
        emit('7J', {'Recurrence ID': rid, 'Event Code': c})
    for _ in range(random.randint(1,3)):
        if random.random()<0.5:
            emit('7K', {'Recurrence ID': rid, 'Participant Type': 'STAFF',
                        'Participant ID': staff()})
        else:
            emit('7K', {'Recurrence ID': rid, 'Participant Type': 'PERSON',
                        'Participant ID': random.choice(cs_people)})
    if random.random()<0.3:
        ap = write_doc("objects","rec%d"%rid,'pdf')
        emit('7L', {'Recurrence ID': rid, 'Document Name': ap, 'Document ID': '',
                    'User ID': staff(), 'Attached Date': rdate(),
                    'Text': random.choice(ATTACH_TEXTS), 'File Name': os.path.basename(ap)})
    if random.random()<0.3:
        emit('7M', {'Recurrence ID': rid, '7M Sequence Number': '',
                    'Text': random.choice(EVENT_NOTES), 'Date': rdate(),
                    'Time': rtime(), 'User ID': staff()})
    if all_wf and random.random()<0.3:
        emit('7N', {'Recurrence ID': rid, 'Workflow ID': random.choice(all_wf)})
    series.append(rid)

for i in range(EVENTS):
    eid = event_seq()
    rid = random.choice(series) if (series and random.random()<0.3) else ''
    contact = random.choice(cs_people)
    ad = random_address()
    sd = rdate(0.7, 1.0)
    emit('7A', {'Event ID': eid, 'Recurrence ID': rid,
                'Event Description': random.choice(EVENT_TITLES),
                'Contact': contact, 'County': ad['county'], 'Organization': random.choice(ORGS),
                'Start Date': sd, 'Start Time': rtime(),
                'End Date': sd, 'End Time': rtime(),
                'Time Zone': random.choice(TIMEZONES),
                'Location': random.choice(LOCATIONS),
                'Status': random.choice(['Pending','Approved','Tentative','Declined']),
                'Private Flag': random.choice(['','Y']),
                'Scheduled Date': rdate(), 'Scheduled by': staff(),
                'Revision Date': rdate(), 'Revised By': staff(),
                'Address line 1': ad['line1'], 'Address line 2': ad['line2'],
                'Address line 3': '', 'Address line 4': '',
                'City': ad['city'], 'State Code': ad['state'], 'Zip Code': ad['zip'],
                'Country': 'USA'})
    for c in random.sample(EVENT_CODES, random.randint(0,3)):
        emit('7B', {'Event ID': eid, 'Event Code': c})
    for _ in range(random.randint(0,3)):
        if random.random()<0.5:
            emit('7C', {'Event ID': eid, 'Participant Type': 'STAFF',
                        'Participant ID': staff()})
        else:
            emit('7C', {'Event ID': eid, 'Participant Type': 'PERSON',
                        'Participant ID': random.choice(cs_people)})
    if random.random()<0.3:
        if random.random()<0.5 and library:
            emit('7D', {'Event ID': eid, 'Document Name': '',
                        'Document ID': random.choice(library), 'User ID': staff(),
                        'Attached Date': rdate(), 'Text': random.choice(ATTACH_TEXTS), 'File Name': ''})
        else:
            ap = write_doc("objects","ev%d"%eid,random.choice(['pdf','docx']))
            emit('7D', {'Event ID': eid, 'Document Name': ap, 'Document ID': '',
                        'User ID': staff(), 'Attached Date': rdate(),
                        'Text': random.choice(ATTACH_TEXTS), 'File Name': os.path.basename(ap)})
    if random.random()<0.3:
        emit('7E', {'Event ID': eid, '7E Sequence Number': '',
                    'Text': random.choice(EVENT_NOTES), 'Date': rdate(),
                    'Time': rtime(), 'User ID': staff()})
    if all_wf and random.random()<0.3:
        emit('7F', {'Event ID': eid, 'Workflow ID': random.choice(all_wf)})

# ---------------------------------------------------------------- write .dat files
os.makedirs(DATA, exist_ok=True)
# Serialization comes from the profile.
#
# The older Word revisions of the format called records "variable length ASCII";
# the published SAM.gov PDF calls for "8-bit character encoding that preserves
# accented characters". That change is why the default is cp1252 rather than
# ascii -- 7-bit cannot hold a constituent named Núñez. See the [serialization]
# comments in profiles/j10-v4.toml for the full rationale and the alternatives
# (utf-8 included, with its trade-offs).
#
# on_unmappable="error" means a character the charset cannot represent stops the
# run instead of being silently replaced. The old code used errors='replace',
# which turned "José" into "Jos?" and said nothing. Under utf-8 nothing is
# unmappable, so this guard goes quiet -- deliberately, and documented.
CHARSET   = SER.get("charset", "cp1252")
ERRORS    = "strict" if SER.get("on_unmappable", "error") == "error" else "replace"
DELIM     = SER.get("delimiter", "\t")
NEWLINE   = SER.get("newline", "\r\n")
MAX_REC   = SER.get("max_record", 32768)

total, oversize = 0, 0
for code in sorted(rows):
    fn = "out_%s.dat" % (code if code == '8A' else code.lower())
    try:
        with open(os.path.join(DATA, fn), 'w', newline='',
                  encoding=CHARSET, errors=ERRORS) as f:
            for rec in rows[code]:
                line = DELIM.join(rec)
                if len(line.encode(CHARSET, errors='replace')) > MAX_REC:
                    oversize += 1
                f.write(line + NEWLINE)
    except UnicodeEncodeError as exc:
        sys.exit("%s: a value cannot be encoded as %s (%s).\n"
                 "Either widen [serialization] charset in the profile or fix the value."
                 % (fn, CHARSET, exc))
    total += len(rows[code])

print("=== SCDIF synthetic dataset generated ===")
print("profile: %s (%s)" % (PROFILE.get("name"), PROFILE.get("spec_version")))
print("encoding: %s, errors=%s" % (CHARSET, ERRORS))
if oversize:
    print("WARNING: %d record(s) exceed the %d-byte limit" % (oversize, MAX_REC))
if _synthesized:
    print("fields filled from their role (not supplied by this script):")
    for code in sorted(_synthesized):
        print("   %-3s %s" % (code, ", ".join(sorted(_synthesized[code]))))
if _narrowed:
    print("values replaced to satisfy a closed value set in this profile:")
    for code in sorted(_narrowed):
        print("   %-3s %s" % (code, ", ".join(sorted(_narrowed[code]))))
if _dropped:
    print("values supplied for fields this profile does not define (ignored):")
    for code in sorted(_dropped):
        print("   %-3s %s" % (code, ", ".join(sorted(_dropped[code]))))
print("people: %d | households: %d | 6A library: %d | events: %d | series: %d"
      % (len(people), HOUSEHOLDS, LIBRARY, EVENTS, SERIES))
print("records by type:")
for code in sorted(rows):
    if rows[code]:
        print("  %-3s %6d" % (code, len(rows[code])))
print("TOTAL records: %d" % total)
print("document files written: %d" % _doc_count[0])
print("output: %s" % BASE)
