"""ICT vs non-ICT, decided per job from its ROLE (not the employer's industry).

ICT  = software, web/mobile, cloud/DevOps, cyber security, networks & telecom,
       data/AI/BI, ERP/CRM, IT support & infrastructure, QA automation, IT
       management. A sales manager at a software house is NOT ICT; a developer
       at a hotel IS.
Non-ICT = everything else (cooks, cleaners, drivers, nurses, accountants, …).

Signals, strongest first:
  1. the job title                              (all portals)
  2. the portal's job-function category         (GulfTalent "IT - Software &
     Web Development" / "IT - Network Administration")
  3. skills listed on the job                   (Naukrigulf keywords)
2 and 3 never override a title that names a non-tech role. The employer's
industry is NOT used: an HR manager at a software company is not ICT.
Teaching / academic posts are education (non-ICT), even in computer science.
"""
from __future__ import annotations

import re

# Bump when the rules change: the worker then re-classifies every stored job.
CLASSIFIER_VERSION = 2

ICT = "ict"
NON_ICT = "non_ict"
SECTORS = (ICT, NON_ICT)

_F = re.I

# Titles that are ICT on their own.
_ICT_TITLE = re.compile(
    r"\b("
    # software & web
    r"software|developer|programmer|coder|full[\s-]?stack|front[\s-]?end|back[\s-]?end"
    r"|web\s*(?:designer|master)|webmaster|mobile\s*app|ios|android|flutter|react(?:\.?js)?"
    r"|angular|vue(?:\.?js)?|node(?:\.?js)?|javascript|typescript|java|python|golang"
    r"|\.net|dot\s?net|c\#|c\+\+|php|laravel|django|ruby|rails|scala|kotlin|sharepoint"
    r"|servicenow|salesforce|odoo|sap|oracle|erp|dynamics\s*(?:365|crm|ax|nav)|d365"
    r"|crm\s*(?:developer|consultant|administrator|admin|specialist|engineer)"
    r"|blockchain|game\s*developer|embedded\s*software|firmware|api|microservices"
    r"|integration\s*(?:developer|engineer|specialist)|mulesoft|informatica"
    # cloud, infra, devops
    r"|devops|devsecops|sre|site\s*reliability|cloud|aws|azure|gcp|kubernetes|docker"
    r"|terraform|linux|unix|vmware|citrix|active\s*directory|windows\s*(?:server|admin\w*)"
    r"|sys\s*admin|system(?:s)?\s*(?:administrator|admin|engineer|analyst)"
    r"|infrastructure\s*(?:engineer|architect|specialist|manager)|data\s*cent(?:er|re)"
    r"|network\s*(?:engineer|administrator|admin|architect|security|support|technician"
    r"|specialist|analyst|operations)|noc|soc"
    # security
    r"|cyber|cybersecurity|information\s*security|infosec|it\s*security|security\s*"
    r"(?:analyst|engineer|architect|consultant|specialist)|penetration|pen\s*test\w*"
    r"|ethical\s*hack\w*|siem|firewall|identity\s*(?:and|&)\s*access"
    # data & AI
    r"|data\s*(?:scientist|engineer|analyst|architect|warehouse|modeler|science)"
    r"|database|dba|big\s*data|etl|bi\s*(?:developer|analyst|engineer|consultant)"
    r"|business\s*intelligence|power\s*bi|tableau|machine\s*learning|ml\s*engineer"
    r"|mlops|deep\s*learning|artificial\s*intelligence|computer\s*vision|nlp|llm"
    r"|generative\s*ai|ai\s*(?:engineer|specialist|developer|scientist|architect|lead"
    r"|solutions?|tech\w*|product|platform|automation|model\w*|search|project)"
    r"|ai\s*/\s*ml|data\s*(?:&|and)\s*ai|(?:head|director|lead)\s*of\s*data"
    r"|data\s*(?:governance|steward\w*|management|analytics|quality|platform|ops"
    r"|modell?ing|engineering|centre|center|lake|pipeline)|master\s*data"
    # QA (software only - not construction QA/QC)
    r"|software\s*(?:test\w*|qa)|qa\s*automation|test\s*automation|automation\s*test\w*"
    r"|manual\s*test\w*|selenium|qa\s*engineer\s*\(software|quality\s*assurance\s*automation"
    r"|software\s*quality|qa\s*(?:automation\s*)?engineer|quality\s*engineering"
    r"|performance\s*test\w*|platform\s*engineer|forward[\s-]?deployed"
    r"|microsoft\s*365|m365|office\s*365|sailpoint|identityiq|appian|xsoar|agentic"
    r"|solution\s*support|ai\s*infrastructure|ict|application\s*security|it\s*pm"
    r"|backup\s*(?:specialist|engineer|administrator)|storage\s*(?:engineer|administrator)"
    r"|digital\s*forensics|incident\s*response|red\s*hat|openshift|hpc"
    r"|microsoft\s*(?:infrastructure|exchange|azure)|exchange\s*(?:server|engineer|admin\w*)"
    r"|information\s*systems?\s*(?:manager|analyst|specialist|officer|engineer)"
    r"|data\s*(?:architecture|reporting\s*engineer)|ai\s*(?:&|and)\s*(?:technology|data)"
    r"|ai\s*business\s*analyst|geographic\s*information\s*system|gis\s*(?:specialist|analyst"
    r"|developer|engineer)"
    # design & delivery
    r"|ui\s*/?\s*ux|ux|ui\s*designer|scrum\s*master|agile\s*coach|product\s*owner"
    r"|(?:solutions?|enterprise|technical|software|cloud|it|systems?|security|integration"
    r"|data|network|infrastructure)\s*architect"
    r"|tech(?:nical)?\s*lead"
    # support
    r"|help\s*desk|helpdesk|service\s*desk|desktop\s*support|application\s*support"
    r"|technical\s*support|application\s*(?:owner|manager|engineer|specialist)"
    r"|infrastructure\s*administrator|techno[\s-]?functional"
    r"|it\s*(?:support|manager|engineer|specialist|technician|officer|administrator"
    r"|admin|analyst|auditor|audit|coordinator|director|head|lead|consultant|executive"
    r"|infrastructure|operations|project|sales|trainer|instructor|teacher|assistant"
    r"|intern|associate|supervisor)"
    r"|(?:head|director|manager|vp)\s*(?:of\s*)?(?:it|information\s*technology|technology)\b(?!\s*media)"
    r"|information\s*technology|computer\s*(?:science|engineer\w*|technician)"
    r"|cto|cio|chief\s*(?:technology|information|digital|data)\s*officer"
    r"|digital\s*transformation"
    # telecom
    r"|telecom\w*|rf\s*engineer|5g|lte|fib(?:er|re)\s*optic\w*|ftth|core\s*network"
    r")\b",
    _F,
)
# "IT" as a word in a normal-case title ("IT Manager", "Head of IT").
_IT_WORD = re.compile(r"(?<![A-Za-z])IT(?![A-Za-z])")

# Look like ICT words but are not: these win.
_NOT_ICT = re.compile(
    r"\b(cloud\s*kitchen|network\s*marketing|security\s*(?:guard|officer|supervisor"
    r"|personnel)|data\s*entry|java\s*(?:coffee|cafe)|telephone\s*operator"
    r"|telecommunications?\s*agent|butler|data\s*protection\s*officer|ai\s*trainer"
    r"|medical\s*ai|cnc|(?:real\s*estate|property|land|master)\s*developer"
    r"|developer\s*company)\b",
    _F,
)
# Roles that stay non-ICT even with a tech word in the title: selling,
# marketing or recruiting tech ("Cloud Sales Associate"), or teaching it.
_SELLS_OR_TEACHES = re.compile(
    r"\b(sales|account\s*(?:manager|executive|director)|business\s*development|bdr"
    r"|marketing|recruit\w*|talent\s*acquisition|tele\s*caller|telesales"
    r"|teacher|instructor|lecturer|professor|faculty|tutor|trainer|post[\s-]?doc\w*"
    r"|facilit\w*\s*coordinator|procurement|purchas\w*)\b",
    _F,
)
# Clearly non-tech roles: an "IT" industry/category alone doesn't make them ICT.
_NON_TECH_ROLE = re.compile(
    r"\b(sales|account\s*(?:manager|executive)|business\s*development|marketing"
    r"|recruit\w*|talent\s*acquisition|hr|human\s*resources|accountant|accounts"
    r"|finance|fp\s*&\s*a|tax|audit\w*|receptionist|secretary|executive\s*assistant"
    r"|admin(?:istrative)?\s*assistant|office\s*boy|general\s*manager|strategy"
    r"|driver|operator|cleaner|cook|chef|waiter|nurse|physician|doctor|clinical"
    r"|teacher|instructor|lecturer|professor|faculty|tutor|tele\s*caller|telesales"
    r"|cashier|storekeeper|warehouse|logistics|merchandiser|legal|lawyer|contract"
    r"|purchas\w*|procurement|sourcing|electrician|electrical|mechanical|civil"
    r"|graphic|designer|draftsman|draughtsman|linguist|translator|language|speakers?"
    r"|customer\s*(?:success|service|growth)|client\s*partner|relationship\s*manager"
    r"|lead\s*generation|outreach|e-?commerce|fulfil\w*|video|creative)\b",
    _F,
)
# A real tech role inside a title that also names a non-tech role
# ("Salesforce Developer", "Finance Systems Analyst") keeps it ICT.
_TECH_ROLE = re.compile(
    r"\b(developer|programmer|administrator|architect|devops|scientist|technician"
    r"|consultant|system(?:s)?\s*analyst|data\s*analyst|bi\s*analyst|solutions?\s*analyst"
    r"|techno[\s-]?functional|application\s*owner"
    r"|(?:software|cloud|network|data|devops|security|systems?|it|qa|ml|ai)\s*engineer)\b",
    _F,
)
# Portal job-function categories that mean ICT (GulfTalent: "IT - Software &
# Web Development", "IT - Network Administration"). Not "Engineering -
# Electronics & Telecom": that is electricians and electrical engineers.
_ICT_FUNCTION = re.compile(
    r"^(it\b|information\s*technology|software|computer|cyber|data\s*science)",
    _F,
)
# Strong tech skills (Naukrigulf keywords). Two or more → ICT.
_TECH_SKILL = re.compile(
    r"^(java|python|javascript|typescript|react|angular|vue|node(?:\.?js)?|\.net|c#"
    r"|c\+\+|php|laravel|django|golang|kotlin|swift|flutter|android|ios|aws|azure|gcp"
    r"|kubernetes|docker|devops|linux|terraform|jenkins|git|sql\s*server|mysql"
    r"|postgresql|mongodb|oracle\s*dba|spring(?:\s*boot)?|hibernate|microservices"
    r"|rest\s*api|cyber\s*security|siem|firewall|ccna|ccnp|vmware|power\s*bi|tableau"
    r"|machine\s*learning|data\s*science|selenium|salesforce|sap\s*\w+|servicenow)$",
    _F,
)


def _title_is_ict(title: str) -> bool:
    if _ICT_TITLE.search(title):
        return True
    # Uppercase "IT" only counts in a normal-case title; in an ALL-CAPS title
    # "IT" could be any word, so the explicit "it support/manager/…" forms
    # above have to match instead.
    return not title.isupper() and bool(_IT_WORD.search(title))


def classify(
    title: str | None,
    *,
    function_hint: str | None = None,
    skills: str | None = None,
) -> str:
    """Return ICT or NON_ICT for one job."""
    t = " ".join((title or "").split())
    if not t:
        return NON_ICT
    if _NOT_ICT.search(t):
        return NON_ICT
    if _title_is_ict(t):
        # "IT Sales Executive", "Cloud Sales Associate": the role is sales;
        # "Computer Science Teacher": the role is teaching.
        if _SELLS_OR_TEACHES.search(t) and not _TECH_ROLE.search(t):
            return NON_ICT
        if _SELLS_OR_TEACHES.search(t) and re.search(r"\b(teacher|lecturer|professor|faculty)\b", t, _F):
            return NON_ICT
        return ICT
    if _NON_TECH_ROLE.search(t):
        return NON_ICT  # portal hints never turn an HR / sales / trade role into ICT
    if function_hint and _ICT_FUNCTION.search(function_hint.strip()):
        return ICT
    if skills:
        strong = {
            s.strip().lower()
            for s in re.split(r"[,;|]", skills)
            if _TECH_SKILL.match(s.strip())
        }
        if len(strong) >= 2:
            return ICT
    return NON_ICT
