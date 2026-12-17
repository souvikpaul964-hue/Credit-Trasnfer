"""AI-assisted learning-outcome coverage recommendations (advisory layer).

Purpose: help a supervisor/academic reviewer DISCOVER possible learning
coverage and possible learning gaps by assembling evidence. The layer is
advisory only:

- It never approves an outcome, never awards credit and never writes to the
  database.
- It never produces an Equation 3 / Equation 4 value. Eq.3/Eq.4 stay bound to
  explicit simulated or faculty-adjudicated binary decisions.
- "Unknown" (UNCERTAIN) is never silently converted into "not covered".

Existing engines are reused instead of re-implementing scoring:
- `semantic_engine.compare_texts`      -> semantic similarity (Eq.2 engine)
- `equations.cognitive_pair_compatibility` -> cognitive (Bloom) pair evidence
- `curriculum_matching.subject_terms`   -> distinctive topic/skill terms
- `curriculum_evolution_engine`-style clause split of the OFFICIAL course
  objectives for the source-outcome <-> source-module bridge.

Every threshold below is a DOCUMENTED PROTOTYPE DEFAULT of this advisory
layer (not an empirically validated accuracy claim). The research paper
explicitly forbids fabricated accuracy results, and no expert-labelled
outcome set exists yet for calibration.

Recommendation statuses:
- LIKELY_COVERED : substantial positive multi-signal evidence exists.
- POSSIBLE_GAP   : specific target topics/skills have documented weak/absent
                   source support (concrete terms named).
- UNCERTAIN      : evidence is incomplete, ambiguous, contradictory or only
                   title-level.
"""
from __future__ import annotations

import json
import re
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.engines.equations import cognitive_pair_compatibility
from app.engines.semantic_engine import compare_texts
from app.models import (
    AISuggestion,
    Analysis,
    OutcomeMapping,
    SyllabusCourse,
    SyllabusDocument,
    SyllabusOutcome,
)
from app.services.analysis_service import _get_settings
from app.services.curriculum_matching import subject_terms
from app.services.detailed_syllabus import infer_bloom
from app.services.outcome_pair_registry import CoursePair, get_pair

RECOMMENDATION_LABEL = "PROVISIONAL EXPERIMENTAL RECOMMENDATION"
RECOMMENDATION_DISCLAIMER = (
    "AI-generated advisory recommendation from imported detailed-syllabus text. "
    "It is NOT an institutional finding, NOT a faculty decision and grants no "
    "academic credit. Faculty adjudication remains required."
)

# --- documented prototype defaults for this advisory layer -------------------
# Candidate floor for a source outcome (mirrors pairing_thresholds.partial).
CO_CANDIDATE_SIMILARITY_MIN = 0.65
# Module-content evidence floors (mirrors matching_thresholds gates).
MODULE_EVIDENCE_STRONG = 0.85
MODULE_EVIDENCE_WEAK = 0.75
# Distinctive-term support ratios (target terms found in the source corpus).
TERM_SUPPORT_STRONG = 0.50
TERM_SUPPORT_GAP = 0.34
# Cognitive (inferred Bloom) compatibility floor below which the depth
# evidence is treated as contradicting the topic evidence.
COGNITIVE_COMPAT_MIN = 0.60
# Target cognitive level from which an unmet operation depth is treated as a
# competency gap (B4 = analyse/evaluate, B5 = create).
DEPTH_GAP_MIN = 4
# Maximum number of source outcomes / modules reported as supporting evidence.
MAX_SUPPORTING_OUTCOMES = 4
MAX_SUPPORTING_MODULES = 3

# --- concept layer -----------------------------------------------------------
# A missing WORD is not a missing academic CONCEPT. Cognitive action verbs
# ("select", "justify", "estimate", "apply" ...) and assessment qualifiers
# ("common", "given", "suitable", "proper" ...) describe HOW a student is asked
# to act, not WHAT is taught. Their absence from the source corpus therefore
# cannot by itself prove a learning gap.
#
# The concept set of a text is its content-bearing terms minus this stoplist.
# A concept gap additionally requires corroboration: the absent concept must
# be absent from the ENTIRE source course corpus (every source outcome and
# every source module) and the best candidate must fail to support it.
CONCEPT_STOPWORDS = {
    # plain English function words
    "and", "or", "of", "for", "the", "in", "to", "with", "on", "a", "an", "is",
    "are", "by", "from", "as", "its", "this", "that", "these", "those", "was",
    "were", "be", "been", "at", "it", "their", "they", "them", "we", "you", "i",
    "have", "has", "had", "not", "no", "so", "if", "then", "than", "which",
    "who", "what", "when", "where", "how", "into", "out", "up", "down", "over",
    "also", "such", "each", "any", "all", "both", "one", "two", "three", "four",
    "five", "six", "seven", "eight", "nine", "ten", "first", "second", "third",
    # cognitive / Bloom action verbs (operations, not concepts)
    "define", "describ", "explain", "illustrat", "differentiate", "demonstrat",
    "state", "write", "analyz", "analys", "apply", "establish", "execut",
    "perform", "express", "measur", "underlin", "identif", "recogniz",
    "appris", "relat", "estimat", "select", "justif", "evaluat", "compar",
    "solut", "creat", "use", "utiliz", "acquir", "enabl", "familiariz",
    "highlight", "implement", "explor", "discover", "cover", "structur",
    "navigat", "predict", "build", "construct", "examin", "investigat",
    "critiqu", "judg", "generat", "produc", "formulat", "plan", "organis",
    "organiz", "check", "test", "maintain", "report", "submit", "document",
    "understand", "comprehend", "learn", "know", "familiar", "choose", "pick",
    "determin", "decid", "conclud", "infer", "deduc", "deriv", "prove",
    "verif", "validat", "confirm", "ensure", "review", "revis", "refin",
    "optimiz", "optimis", "improv", "enhanc", "specif", "clarif", "interpret",
    "apprais", "categoriz", "classif", "critic", "judg", "organis",
    # assessment qualifiers / non-concept adjectives and adverbs
    "common", "given", "suitabl", "appropriat", "real", "life", "proper",
    "actual", "critical", "different", "variou", "variety", "kind", "type",
    "basic", "fundamental", "simple", "elementary", "special", "main",
    "other", "good", "better", "best", "worst", "more", "most", "less",
    "least", "high", "low", "large", "small", "new", "old", "able",
    "possible", "relevant", "useful", "helpful", "particular", "general",
    "specific", "necessary", "important", "significant", "successful",
    "effective", "efficient", "proper", "systematic", "brief", "short",
    "long", "full", "part", "number", "level", "degree", "value", "values",
    "result", "results", "case", "cases", "example", "examples", "way",
    "ways", "time", "times", "way", "point", "points", "line", "lines",
    "content", "contents", "detail", "details", "information", "knowledge",
    "skill", "skills", "ability", "abilities", "concept", "concepts",
    "principle", "principles", "technique", "techniques", "method", "methods",
    "methodology", "approach", "approaches", "engineering", "engineer",
    "science", "scientific", "technology", "course", "subject", "department",
    "studies", "study", "theory", "lab", "laboratory", "practical", "practice",
    "semester", "module", "unit", "credit", "elective", "core", "problem",
    "problems", "task", "tasks", "activity", "activities", "operation",
    "operations", "handling", "programming", "program", "programs", "code",
    "software", "hardware", "computer", "system", "systems", "model", "models",
    "structure", "structures", "type", "types", "application", "applications",
    "role", "roles", "case", "cases", "basic", "basics", "fundamental",
    "fundamentals", "introduction", "introductory", "advanced", "general",
    "design", "designed", "designing", "quality", "standard", "standards",
    "good", "practice", "principle", "concept", "criteria", "aspect", "aspects",
    "need", "needs", "requirement", "requirements", "purpose", "objectives",
    "objective", "focus", "emphasis", "scope", "context", "issue", "issues",
    "factor", "factors", "element", "elements", "aspect", "item", "items",
    # additional cognitive verbs / qualifiers seen in the syllabus wording
    "distinguish", "involve", "alternative", "broad", "key", "major",
    "observed", "result", "selected", "proper", "readable", "tested",
    "documented", "integrated", "computational", "processing", "numerical",
    "modular", "library", "libraries", "pseudocode", "record", "records",
    "implementation", "implementing", "comparison", "comparing", "behaviour",
    "behavior", "executing", "execute", "input", "output", "outputs", "inputs",
}


def _concept_aliases(word: str) -> set[str]:
    """Morphological variants of a concept so that "algorithmic" matches
    "algorithm" and "theoretical" matches "theory"."""
    aliases = {word}
    if word.endswith("ically") and len(word) > 8:
        aliases.add(word[:-6] + "y")
    if word.endswith("ical") and len(word) > 7:
        aliases.add(word[:-4] + "y")
    if word.endswith("ic") and len(word) > 6:
        aliases.add(word[:-2])
    return aliases


def _concept_present(word: str, corpus: set[str]) -> bool:
    return bool(_concept_aliases(word) & corpus)


def _max_bloom_in_text(text: Optional[str]) -> Optional[int]:
    """Highest Bloom tier of ANY verb in the text, using the SAME lexicon.

    `infer_bloom` takes the FIRST known verb, so an outcome such as "Define
    and illustrate the time and space complexities to ANALYZE the algorithms"
    is stored as B0 even though it also contains a B4 operation. This helper
    reuses the same lexicon and exposes that as a DISCLOSED diagnostic. It is
    still inferred and never faculty-approved.
    """
    import re as _re

    tokens = _re.findall(r"[a-z']+", (text or "").lower())
    levels = [
        infer_bloom(tok)[0]
        for tok in tokens
    ]
    known = [lv for lv in levels if lv is not None]
    return max(known) if known else None


def _singular_word(word: str) -> str:
    """Light singularisation so concept families match across word forms."""
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _is_concept_stopword(word: str) -> bool:
    """True when a word is a cognitive verb / qualifier / scaffolding word.

    The stoplist is written with stems ("describ", "illustrat", "justif"), so
    the word is matched against its regular inflectional forms. This keeps
    "describe", "describing" and "described" out of the concept set, while
    leaving genuine subject nouns such as "algorithm" or "algorithmic" in.
    """
    candidates = {word}
    if word.endswith("ing") and len(word) > 5:
        candidates.add(word[:-3])
    if word.endswith("ed") and len(word) > 4:
        candidates.add(word[:-2])
    if word.endswith("es") and len(word) > 4:
        candidates.add(word[:-2])
    if word.endswith("s") and len(word) > 3:
        candidates.add(word[:-1])
    if word.endswith("e") and len(word) > 4:
        candidates.add(word[:-1])
    if word.endswith("ally") and len(word) > 6:
        candidates.add(word[:-4])
    if word.endswith("ically") and len(word) > 8:
        candidates.add(word[:-6])
    if word.endswith("ical") and len(word) > 7:
        candidates.add(word[:-4])
    if word.endswith("ic") and len(word) > 6:
        candidates.add(word[:-2])
    return any(c in CONCEPT_STOPWORDS for c in candidates)


def concept_terms(text: Optional[str]) -> set[str]:
    """Content-bearing academic concepts of a text.

    A concept is a subject noun/verb-object that names WHAT is taught.
    Cognitive action verbs and assessment qualifiers are excluded because
    their absence never proves that a concept is missing.
    """
    if not text:
        return set()
    words = re.findall(r"[a-z0-9]+", text.lower())
    out: set[str] = set()
    for w in words:
        if len(w) < 3:
            continue
        s = _singular_word(w)
        if _is_concept_stopword(s):
            continue
        out.add(s)
    return out

# Structural words that appear in almost every data-structure syllabus
# fragment. They must NOT count as topic evidence when linking a source
# outcome to a source module through the official objectives.
GENERIC_STRUCTURAL_TERMS = {
    "data", "structure", "such", "linear", "non", "various", "variety",
    "kind", "type", "basic", "concept", "content", "detail", "program",
    "write", "state", "illustrate", "describe", "explain", "define",
    "differentiate", "demonstrate", "list", "name", "real", "life",
    "suitable", "common", "given", "select", "justify", "choice",
    "estimate", "algorithmic", "application", "technique", "method",
    "performance", "comparison", "objective", "their", "various",
}

# Grammatical/structural words that can be statistically rare but carry no
# topical meaning ("such as", "their applications", "among all the methods").
# They must never count as topic evidence.
GRAMMATICAL_TERMS = {
    "such", "their", "all", "among", "several", "different", "kind",
    "variou", "various", "objective", "property", "simple", "basic",
    "off", "analysi", "term", "terms", "way", "ways", "part", "type",
}

STATUS_LIKELY_COVERED = "LIKELY_COVERED"
STATUS_POSSIBLE_GAP = "POSSIBLE_GAP"
STATUS_UNCERTAIN = "UNCERTAIN"


def _doc_for(db: Session, year: int) -> SyllabusDocument:
    return db.query(SyllabusDocument).filter(SyllabusDocument.year == year).one()


def _course(db: Session, year: int, code: str) -> SyllabusCourse:
    return (
        db.query(SyllabusCourse)
        .join(
            SyllabusDocument,
            SyllabusDocument.id == SyllabusCourse.syllabus_document_id,
        )
        .filter(SyllabusDocument.year == year, SyllabusCourse.course_code == code)
        .one()
    )


def _clauses(text: Optional[str]) -> list[str]:
    """Split official course objectives into topic fragments.

    Whitespace is normalised FIRST (so hard line wraps do not split a
    sentence), then fragments are cut at sentence punctuation, commas AND at
    topic-introducing conjunctions ("and also", "such as"). Comma and
    conjunction cutting is required because one objectives sentence can
    enumerate several topics ("linear data structures such as stacks, queues
    and their applications, non-linear data structures such as trees and
    their applications and also students can be familiar with various
    sorting, searching and hashing techniques ...").
    """
    if not text:
        return []
    flat = re.sub(r"\s+", " ", text).strip()
    flat = re.sub(r"\band also\b", ";", flat, flags=re.IGNORECASE)
    parts = re.split(r"[.;,]+", flat)
    return [p.strip() for p in parts if p.strip()]


def _module_text(module: Any) -> str:
    return " ".join(
        x for x in (getattr(module, "title", None), getattr(module, "content", None)) if x
    )


def _sim(a: Optional[str], b: Optional[str]) -> tuple[Optional[float], str]:
    detail = compare_texts(a, b)
    if detail.get("status") != "ok":
        return None, detail.get("method") or "unavailable"
    value = detail.get("bounded_score")
    return (float(value) if value is not None else None), (
        detail.get("method") or "unavailable"
    )


def _source_module_links(
    source_course: SyllabusCourse, source_outcomes: list[SyllabusOutcome]
) -> dict[int, list[dict[str, Any]]]:
    """Link source outcomes to source modules through the OFFICIAL objectives.

    The 2023 syllabus objectives are the university's own statement of what the
    course covers (e.g. "non-linear data structures such as trees and their
    applications"). For each source module we consider only the objective
    clauses that mention a term DISTINCTIVE to that module (a term that does
    not occur in any other source module) — a generic clause such as "basic
    data structure and algorithms" must not attach every outcome to every
    module. Within such a clause we count how many distinctive terms of each
    source outcome occur; the outcome with the strongest overlap serves the
    module. This is a documented text bridge, not a new coverage score.
    """
    objectives = source_course.objectives_text or ""
    clauses = _clauses(objectives)
    clause_terms = [subject_terms(c) for c in clauses]
    outcome_terms = {o.id: subject_terms(o.description) for o in source_outcomes}

    # Terms distinctive to ONE source outcome (e.g. "non", "linear" belong to
    # source CO4 only). Such terms are strong bridging evidence even when the
    # word itself is common across the syllabus — that is exactly how the
    # official objectives tie "non-linear data structures such as trees" to
    # the non-linear-data-structure outcome.
    all_outcome_terms: set[str] = set()
    for terms in outcome_terms.values():
        all_outcome_terms |= terms
    outcome_distinctive = {
        o.id: outcome_terms[o.id] - (all_outcome_terms - outcome_terms[o.id])
        for o in source_outcomes
    }
    # Document frequency of a term across the whole source course (outcome
    # texts + module contents). A term that occurs in many places
    # ("data", "structure") cannot identify an outcome; a RARE term ("non")
    # can.
    source_corpus_documents = [o.description for o in source_outcomes] + [
        _module_text(m) for m in source_course.modules
    ]
    document_frequency: dict[str, int] = {}
    for document in source_corpus_documents:
        for term in subject_terms(document):
            document_frequency[term] = document_frequency.get(term, 0) + 1
    rare_terms = {
        term
        for term, count in document_frequency.items()
        if count <= 2 and term not in GRAMMATICAL_TERMS
    }

    module_terms = {
        m.id: subject_terms(_module_text(m)) for m in source_course.modules
    }
    all_module_terms: set[str] = set()
    for terms in module_terms.values():
        all_module_terms |= terms
    # A module's topic is only DISTINCTIVE when the term is rare in the whole
    # source course: it appears in this module only AND in at most one
    # objective fragment. Words such as "data", "structure", "algorithm" or
    # "insertion" occur everywhere and therefore identify no module.
    clause_term_frequency: dict[str, int] = {}
    for terms in clause_terms:
        for term in terms:
            clause_term_frequency[term] = clause_term_frequency.get(term, 0) + 1
    module_frequency: dict[str, int] = {}
    for terms in module_terms.values():
        for term in terms:
            module_frequency[term] = module_frequency.get(term, 0) + 1
    distinctive = {
        m.id: {
            term
            for term in module_terms[m.id]
            if module_frequency.get(term, 0) == 1
            and clause_term_frequency.get(term, 0) <= 1
        }
        for m in source_course.modules
    }

    links: dict[int, list[dict[str, Any]]] = {}
    for module in source_course.modules:
        linked: list[dict[str, Any]] = []
        module_distinctive = distinctive.get(module.id, set())
        for outcome in source_outcomes:
            best_overlap: list[str] = []
            best_clause = ""
            best_distinctive: set[str] = set()
            best_rare: set[str] = set()
            for clause, terms in zip(clauses, clause_terms):
                # the clause must mention a topic term distinctive to THIS
                # module (e.g. "trees" for the trees/graphs module)
                if not (module_distinctive & terms):
                    continue
                shared = sorted(
                    (outcome_terms[outcome.id] & terms) - GENERIC_STRUCTURAL_TERMS
                )
                # Terms distinctive to THIS outcome (e.g. "non", "linear" for
                # source CO4) are bridging evidence even when the word is
                # common across the syllabus — that is exactly how the
                # official objectives tie "non-linear data structures such as
                # trees" to the non-linear-data-structure outcome.
                distinctive_shared = sorted(
                    outcome_distinctive.get(outcome.id, set()) & terms
                )
                # RARE terms (occurring in at most two places of the whole
                # source course) are the decisive evidence: "non" identifies
                # the non-linear-data-structure outcome, while "data" and
                # "structure" identify nothing.
                rare_shared = sorted(
                    (outcome_terms[outcome.id] & terms) & rare_terms
                )
                merged = sorted(set(shared) | set(distinctive_shared))
                # Prefer the clause that actually carries this outcome's own
                # topic wording (its rare/distinctive terms); a generic
                # clause shared with many outcomes must not win.
                strength = (len(rare_shared), len(distinctive_shared))
                best_strength = (
                    len(best_rare),
                    len(best_distinctive),
                )
                if strength > best_strength or (
                    strength == best_strength and len(merged) > len(best_overlap)
                ):
                    best_overlap = merged
                    best_clause = clause
                    best_distinctive = set(distinctive_shared)
                    best_rare = set(rare_shared)
            if best_overlap:
                linked.append({
                    "source_outcome_id": outcome.id,
                    "source_outcome_code": outcome.outcome_code,
                    "shared_objective_terms": best_overlap,
                    "shared_term_count": len(best_overlap),
                    "distinctive_term_count": len(best_distinctive),
                    "rare_term_count": len(best_rare),
                    "rare_terms": sorted(best_rare),
                    "objective_clause": best_clause,
                })
        linked.sort(
            key=lambda row: (
                -row["rare_term_count"],
                -row["distinctive_term_count"],
                -row["shared_term_count"],
            )
        )
        links[module.id] = linked
    return links


def _semantic_outcome_modules(
    source_course: SyllabusCourse, source_outcomes: list[SyllabusOutcome]
) -> dict[int, list[dict[str, Any]]]:
    """Link source outcomes to source modules by their own semantic content.

    The OFFICIAL objectives name only some topics, so an outcome such as
    "the powers of the Legislature, Executive and Judiciary" may have no
    objective clause at all. The existing semantic engine (`compare_texts`)
    links it to the module that actually carries that content. This reuses the
    same engine and the same documented module-evidence floor; it introduces no
    new score.
    """
    links: dict[int, list[dict[str, Any]]] = {}
    for module in source_course.modules:
        rows: list[dict[str, Any]] = []
        module_text = _module_text(module)
        for outcome in source_outcomes:
            value, method = _sim(outcome.description, module_text)
            if value is None or value < MODULE_EVIDENCE_WEAK:
                continue
            rows.append({
                "source_outcome_id": outcome.id,
                "source_outcome_code": outcome.outcome_code,
                "shared_objective_terms": [],
                "shared_term_count": 0,
                "distinctive_term_count": 0,
                "rare_term_count": 0,
                "rare_terms": [],
                "objective_clause": None,
                "semantic_module_similarity": round(value, 6),
                "link_source": "semantic_outcome_to_module",
                "method": method,
            })
        rows.sort(
            key=lambda row: row["semantic_module_similarity"], reverse=True
        )
        links[module.id] = rows
    return links


def _module_similarity(
    target_modules: list[Any], source_modules: list[Any]
) -> list[dict[str, Any]]:
    """Every target-module x source-module content similarity pair."""
    rows: list[dict[str, Any]] = []
    for tm in target_modules:
        for sm in source_modules:
            value, method = _sim(_module_text(tm), _module_text(sm))
            rows.append({
                "target_module_index": tm.module_index,
                "target_module_title": tm.title,
                "target_module_page": tm.source_page,
                "source_module_index": sm.module_index,
                "source_module_title": sm.title,
                "source_module_hours": sm.hours,
                "source_module_page": sm.source_page,
                "module_similarity": value,
                "method": method,
            })
    rows.sort(
        key=lambda r: r["module_similarity"] if r["module_similarity"] is not None else -1.0,
        reverse=True,
    )
    return rows


def _eq3_cross_reference(
    db: Session, target_outcome_ids: list[int]
) -> dict[int, dict[str, Any]]:
    """Cross-reference to the ANALYSIS engine's Eq.3 layer (read-only).

    This advisory service never computes Eq.3/Eq.4. It reports what the
    analysis engine already stores for the same target outcome — the human
    reviewer's binary decision first, otherwise the AI-provisional Eq.3
    suggestion — so a reader can see that a LIKELY_COVERED label above is a
    multi-signal advisory suggestion while Eq.3 is the weighted coverage
    indicator with its own documented threshold. Similarity is never a
    probability and never proven coverage.
    """
    out: dict[int, dict[str, Any]] = {}
    if not target_outcome_ids:
        return out
    try:
        threshold = float(_get_settings(db).get("coverage_threshold", 0.75))
    except Exception:
        threshold = 0.75
    latest = db.query(Analysis).order_by(Analysis.id.desc()).first()
    note = (
        "Cross-reference to the analysis engine's Eq.3 layer. "
        f"LIKELY_COVERED/POSSIBLE_GAP above is a multi-signal advisory label; "
        f"Eq.3 is the weighted coverage indicator evaluated at threshold "
        f"{threshold}. Similarity is not probability and not proven coverage; "
        "the advisory label never writes covered_flag and never approves an "
        "outcome."
    )
    mappings: dict[int, OutcomeMapping] = {}
    if latest is not None:
        for m in (
            db.query(OutcomeMapping)
            .filter(
                OutcomeMapping.analysis_id == latest.id,
                OutcomeMapping.target_outcome_id.in_(target_outcome_ids),
            )
            .all()
        ):
            mappings.setdefault(m.target_outcome_id, m)
    ai_sugs: dict[int, dict[str, Any]] = {}
    if latest is not None:
        for s in (
            db.query(AISuggestion)
            .filter(
                AISuggestion.analysis_id == latest.id,
                AISuggestion.kind == "outcome",
                AISuggestion.ref_id.in_(target_outcome_ids),
            )
            .all()
        ):
            if s.ref_id is None or not s.payload_json:
                continue
            try:
                payload = json.loads(s.payload_json)
            except ValueError:
                continue
            ai_sugs.setdefault(s.ref_id, payload)
    for oid in target_outcome_ids:
        m = mappings.get(oid)
        ai_payload = ai_sugs.get(oid) or {}
        human_flag = m.covered_flag if m is not None else None
        if human_flag is True:
            decision, source = "covered", "human_reviewer"
        elif human_flag is False:
            decision, source = "not_covered", "human_reviewer"
        elif ai_payload.get("decision") in ("covered", "not_covered", "uncertain",
                                            "insufficient_evidence"):
            decision = ai_payload.get("decision")
            source = "ai_provisional"
        else:
            decision, source = "unresolved", "none"
        out[oid] = {
            "eq3_indicator": decision,
            "decision_source": source,
            "similarity": (
                ai_payload.get("similarity")
                if m is None or m.similarity is None
                else m.similarity
            ),
            "coverage_threshold": float(
                ai_payload.get("coverage_threshold") or threshold
            ),
            "human_covered_flag": human_flag,
            "analysis_id": latest.id if latest is not None else None,
            "note": note,
        }
    return out


def generate_recommendations(
    db: Session, pair: Optional[CoursePair] = None
) -> list[dict[str, Any]]:
    """Produce one advisory recommendation per target outcome (read-only).

    The same evidence-grounded logic runs for every registered course pair;
    the pair only selects which source and target courses are compared.
    """
    pair = pair or get_pair(None)
    src_course = _course(db, pair.source_year, pair.source_code)
    tgt_course = _course(db, pair.target_year, pair.target_code)
    src_doc = _doc_for(db, pair.source_year)
    tgt_doc = _doc_for(db, pair.target_year)

    src_outcomes = sorted(src_course.outcomes, key=lambda o: o.outcome_code)
    tgt_outcomes = sorted(tgt_course.outcomes, key=lambda o: o.outcome_code)
    src_modules = list(src_course.modules)
    tgt_modules = list(tgt_course.modules)

    links = _source_module_links(src_course, src_outcomes)
    semantic_links = _semantic_outcome_modules(src_course, src_outcomes)
    # A source outcome serves a source module when the OFFICIAL objectives
    # bridge it, or when the semantic engine shows the outcome's own content
    # is carried by that module. Both links use existing engines.
    outcome_modules_by_id: dict[int, list[Any]] = {}
    for module in src_modules:
        linked_ids = {
            row["source_outcome_id"] for row in links.get(module.id, [])
        } | {
            row["source_outcome_id"] for row in semantic_links.get(module.id, [])
        }
        outcome_modules_by_id[module.id] = [
            o for o in src_outcomes if o.id in linked_ids
        ]
    src_corpus_terms = subject_terms(
        " ".join(
            [o.description for o in src_outcomes]
            + [_module_text(m) for m in src_modules]
        )
    )
    # Concept-level view of the WHOLE source course: every concept that the
    # source teaches anywhere (outcomes + modules + official objectives).
    src_corpus_concepts = concept_terms(
        " ".join(
            [o.description for o in src_outcomes]
            + [_module_text(m) for m in src_modules]
            + [src_course.objectives_text or ""]
        )
    )
    module_pairs = _module_similarity(tgt_modules, src_modules)

    recommendations: list[dict[str, Any]] = []
    for t in tgt_outcomes:
        t_terms = sorted(subject_terms(t.description))
        supported_terms = [w for w in t_terms if w in src_corpus_terms]
        absent_terms = [w for w in t_terms if w not in src_corpus_terms]
        term_support_ratio = (
            len(supported_terms) / len(t_terms) if t_terms else 0.0
        )

        # --- CONCEPT layer ---------------------------------------------------
        # Concepts are the content-bearing terms of the target outcome. Words
        # that are merely missing (cognitive verbs, qualifiers) are reported
        # separately as a lexical diagnostic and never prove a gap.
        t_concepts = concept_terms(t.description)
        absent_concepts = sorted(
            c for c in t_concepts if not _concept_present(c, src_corpus_concepts)
        )
        present_concepts = sorted(
            c for c in t_concepts if _concept_present(c, src_corpus_concepts)
        )

        # Target module that carries this outcome (semantic, engine).
        target_module_scores = []
        for tm in tgt_modules:
            value, _method = _sim(t.description, _module_text(tm))
            target_module_scores.append((tm, value))
        target_module_scores.sort(
            key=lambda row: row[1] if row[1] is not None else -1.0, reverse=True
        )
        target_module, target_module_sim = target_module_scores[0]
        target_modules_evidence = [
            {
                "module_index": tm.module_index,
                "module_type": tm.module_type,
                "title": tm.title,
                "hours": tm.hours,
                "source_page": tm.source_page,
                "outcome_similarity": value,
            }
            for tm, value in target_module_scores
        ]

        # Source modules that carry the same content as the target module.
        chain = [
            row for row in module_pairs
            if row["target_module_index"] == target_module.module_index
        ]
        best_chain = chain[0] if chain else None

        # Every source outcome is evaluated; none is excluded because another
        # one has a higher cosine score.
        matched_source_module_id = (
            next(
                (
                    m.id for m in src_modules
                    if m.module_index == best_chain["source_module_index"]
                ),
                -1,
            )
            if best_chain
            else -1
        )
        matched_module_links = links.get(matched_source_module_id, [])

        supporting: list[dict[str, Any]] = []
        for s in src_outcomes:
            co_sim, method = _sim(s.description, t.description)
            cog = cognitive_pair_compatibility(s.bloom_level, t.bloom_level)
            cog_value = cog.value if cog.status.value == "ok" else None
            outcome_modules = [
                m for m in src_modules
                if any(
                    o.id == s.id for o in outcome_modules_by_id.get(m.id, [])
                )
            ]
            chain_sim = None
            chain_module = None
            if outcome_modules and best_chain is not None:
                rows = [
                    row for row in module_pairs
                    if row["target_module_index"] == best_chain["target_module_index"]
                    and row["source_module_index"] in {
                        m.module_index for m in outcome_modules
                    }
                ]
                if rows:
                    top = rows[0]
                    chain_sim = top["module_similarity"]
                    chain_module = top
            bridge_row = next(
                (
                    l for l in matched_module_links
                    if l["source_outcome_id"] == s.id
                ),
                None,
            )
            bridge_count = bridge_row["shared_term_count"] if bridge_row else 0
            bridge_distinctive = (
                bridge_row["distinctive_term_count"] if bridge_row else 0
            )
            bridge_rare = bridge_row["rare_term_count"] if bridge_row else 0
            s_terms = subject_terms(s.description)
            # Evidence set of this source outcome = its own text plus the
            # source modules it serves. Target-term support is measured on
            # this evidence set, so a source outcome whose module carries the
            # topic is not judged on its wording alone (the CO4 case).
            evidence_terms = set(s_terms)
            for m in outcome_modules:
                evidence_terms |= subject_terms(_module_text(m))
            target_term_support = (
                len(set(t_terms) & evidence_terms) / len(t_terms) if t_terms else 0.0
            )
            # Concept-level support: the candidate's evidence set (its own
            # outcome text + the source modules it serves) covers how many of
            # the TARGET outcome's academic concepts?
            evidence_concepts = concept_terms(s.description)
            for m in outcome_modules:
                evidence_concepts |= concept_terms(_module_text(m))
            covered_target_concepts = sorted(
                c for c in t_concepts if _concept_present(c, evidence_concepts)
            )
            missing_target_concepts = sorted(
                c for c in t_concepts if not _concept_present(c, evidence_concepts)
            )
            target_concept_support = (
                len(covered_target_concepts) / len(t_concepts) if t_concepts else 0.0
            )
            supporting.append({
                "source_outcome_id": s.id,
                "source_outcome_code": s.outcome_code,
                "source_description": s.description,
                "source_page": s.source_page,
                "similarity": co_sim,
                "method": method,
                "cognitive_compatibility": cog_value,
                "cognitive_status": cog.status.value,
                "source_bloom_level": s.bloom_level,
                "target_bloom_level": t.bloom_level,
                "source_bloom_inferred": bool(s.bloom_inferred),
                "target_bloom_inferred": bool(t.bloom_inferred),
                "source_bloom_max_in_text": _max_bloom_in_text(s.description),
                "module_chain_similarity": chain_sim,
                "linked_source_module_indices": [m.module_index for m in outcome_modules],
                "objective_bridge_to_matched_module": bool(bridge_row),
                "objective_bridge_terms": (
                    bridge_row["shared_objective_terms"] if bridge_row else []
                ),
                "objective_bridge_term_count": bridge_count,
                "objective_bridge_distinctive_term_count": bridge_distinctive,
                "objective_bridge_rare_term_count": bridge_rare,
                "objective_bridge_rare_terms": (
                    bridge_row["rare_terms"] if bridge_row else []
                ),
                "objective_clause": bridge_row["objective_clause"] if bridge_row else None,
                "term_support_in_source_corpus": sorted(s_terms & src_corpus_terms),
                "target_term_support": round(target_term_support, 4),
                "covered_target_concepts": covered_target_concepts,
                "missing_target_concepts": missing_target_concepts,
                "target_concept_support": round(target_concept_support, 4),
                "candidate": bool(
                    (co_sim is not None and co_sim >= CO_CANDIDATE_SIMILARITY_MIN)
                    or bool(bridge_row)
                    or (chain_sim is not None and chain_sim >= MODULE_EVIDENCE_STRONG)
                ),
            })

        candidates = [row for row in supporting if row["candidate"]]
        if not candidates:
            candidates = list(supporting)

        # Primary source outcome ranking. Evidence hierarchy:
        #   1. how much of the TARGET outcome's own distinctive terms the
        #      candidate's evidence set (outcome text + its modules) covers,
        #   2. objective-bridge strength for the matched source module,
        #   3. module-chain content similarity,
        #   4. cosine similarity (only as the last tie-breaker).
        # Cosine is deliberately NOT able to outrank topic/module evidence —
        # this is what fixes the CO4 false-best-match.
        def _rank(row: dict[str, Any]) -> tuple:
            return (
                row["objective_bridge_rare_term_count"],
                row["objective_bridge_distinctive_term_count"],
                row["target_concept_support"],
                row["target_term_support"],
                row["objective_bridge_term_count"],
                row["module_chain_similarity"]
                if row["module_chain_similarity"] is not None
                else -1.0,
                row["similarity"] if row["similarity"] is not None else -1.0,
            )

        candidates.sort(key=_rank, reverse=True)
        primary = candidates[0]
        primary_candidates = candidates[:MAX_SUPPORTING_OUTCOMES]

        # Cognitive (Bloom) evidence is evaluated for the outcome that actually
        # carries the evidence (the primary one). A contradicting depth signal
        # makes the recommendation uncertain — Bloom is inferred, never
        # faculty-approved.
        cognitive_primary = primary["cognitive_compatibility"]
        cognitive_values = [
            row["cognitive_compatibility"]
            for row in primary_candidates
            if row["cognitive_compatibility"] is not None
        ]
        cognitive_best = max(cognitive_values) if cognitive_values else None
        cognitive_compatible = (
            cognitive_primary is not None
            and cognitive_primary >= COGNITIVE_COMPAT_MIN
        )
        cognitive_contradicted = (
            cognitive_primary is not None
            and cognitive_primary < COGNITIVE_COMPAT_MIN
        )

        module_evidence_strong = bool(
            best_chain
            and best_chain["module_similarity"] is not None
            and best_chain["module_similarity"] >= MODULE_EVIDENCE_STRONG
        )
        module_evidence_weak = bool(
            best_chain
            and best_chain["module_similarity"] is not None
            and best_chain["module_similarity"] < MODULE_EVIDENCE_WEAK
        )
        co_best = max(
            (row["similarity"] for row in supporting if row["similarity"] is not None),
            default=None,
        )
        candidate_term_support = max(
            (row["target_term_support"] for row in candidates), default=0.0
        )
        # Concept-level view of the best candidate.
        candidate_concept_support = max(
            (row["target_concept_support"] for row in candidates), default=0.0
        )
        # A CONCEPT gap needs corroboration: the absent concept must be absent
        # from the ENTIRE source course corpus, and no candidate's evidence set
        # may cover it.
        concept_gap = bool(
            absent_concepts
            and candidate_concept_support < TERM_SUPPORT_GAP
            and not present_concepts
        )
        # A DEPTH gap: the target demands an operation level that no source
        # outcome demonstrates for the matching topic. The highest verb level
        # found ANYWHERE in the source outcome text is used, so a first-verb
        # lexicon artefact cannot be mistaken for a missing competency.
        strong_candidates = [
            row for row in candidates
            if row["target_concept_support"] >= TERM_SUPPORT_STRONG
        ] or candidates
        source_bloom_levels = [
            row["source_bloom_level"]
            for row in strong_candidates
            if row["source_bloom_level"] is not None
        ]
        max_source_bloom = max(source_bloom_levels) if source_bloom_levels else None
        source_max_text_bloom = [
            row["source_bloom_max_in_text"]
            for row in strong_candidates
            if row.get("source_bloom_max_in_text") is not None
        ]
        max_source_text_bloom = (
            max(source_max_text_bloom) if source_max_text_bloom else None
        )
        target_max_text_bloom = _max_bloom_in_text(t.description)
        depth_gap = bool(
            t.bloom_level is not None
            and t.bloom_level >= DEPTH_GAP_MIN
            and max_source_bloom is not None
            and max_source_bloom < t.bloom_level
            and (
                max_source_text_bloom is None
                or max_source_text_bloom < t.bloom_level
            )
        )
        # A stored-level conflict that disappears when every verb in the source
        # text is considered is a LEXICON ARTEFACT, not a competency gap.
        bloom_conflict_is_artefact = bool(
            cognitive_contradicted
            and max_source_text_bloom is not None
            and t.bloom_level is not None
            and max_source_text_bloom >= t.bloom_level
        )
        # Conflicting evidence: the module-chain evidence and the concept-level
        # evidence disagree about which source outcome carries this target
        # outcome. That contradiction must be surfaced, never hidden.
        evidence_conflicts: list[dict[str, Any]] = []
        chain_candidates = [
            row for row in candidates
            if row["module_chain_similarity"] is not None
        ]
        if chain_candidates:
            chain_best = max(
                chain_candidates, key=lambda row: row["module_chain_similarity"]
            )
            concept_best = max(
                candidates, key=lambda row: row["target_concept_support"]
            )
            if (
                chain_best["source_outcome_id"] != concept_best["source_outcome_id"]
                and chain_best["target_concept_support"] < TERM_SUPPORT_GAP
                and concept_best["target_concept_support"] > chain_best[
                    "target_concept_support"
                ]
                and chain_best["module_chain_similarity"]
                > (concept_best["module_chain_similarity"] or -1.0)
            ):
                evidence_conflicts.append({
                    "kind": "topic_conflict",
                    "source_outcome_code": chain_best["source_outcome_code"],
                    "detail": (
                        f"Module-level evidence favours {chain_best['source_outcome_code']} "
                        f"(module chain {chain_best['module_chain_similarity']:.3f}) but its "
                        "evidence set does not cover the target's academic "
                        f"concepts ({chain_best['target_concept_support']:.2f}), while "
                        f"{concept_best['source_outcome_code']} covers them better "
                        f"({concept_best['target_concept_support']:.2f})."
                    ),
                })
        if cognitive_contradicted:
            evidence_conflicts.append({
                "kind": "cognitive_conflict",
                "source_outcome_code": primary["source_outcome_code"],
                "detail": (
                    f"Inferred cognitive levels contradict (source B"
                    f"{primary['source_bloom_level']} vs target B{t.bloom_level}, "
                    f"S_cog={cognitive_primary}); Bloom is inferred, never "
                    "faculty-approved."
                ),
            })

        supporting_modules: list[dict[str, Any]] = []
        if best_chain:
            sm = next(
                (m for m in src_modules if m.module_index == best_chain["source_module_index"]),
                None,
            )
            if sm is not None:
                supporting_modules.append({
                    "module_index": sm.module_index,
                    "module_type": sm.module_type,
                    "title": sm.title,
                    "hours": sm.hours,
                    "content": sm.content,
                    "source_page": sm.source_page,
                    "module_similarity": best_chain["module_similarity"],
                    "method": best_chain["method"],
                    "serves_source_outcome": primary["source_outcome_code"],
                    "evidence_role": "content-level module evidence",
                })
        for row in module_pairs:
            if len(supporting_modules) >= MAX_SUPPORTING_MODULES:
                break
            if (
                row["target_module_index"] == target_module.module_index
                and row["source_module_index"] != best_chain["source_module_index"]
                and row["module_similarity"] is not None
                and row["module_similarity"] >= MODULE_EVIDENCE_WEAK
            ):
                sm = next(
                    (m for m in src_modules if m.module_index == row["source_module_index"]),
                    None,
                )
                if sm is None:
                    continue
                supporting_modules.append({
                    "module_index": sm.module_index,
                    "module_type": sm.module_type,
                    "title": sm.title,
                    "hours": sm.hours,
                    "content": sm.content,
                    "source_page": sm.source_page,
                    "module_similarity": row["module_similarity"],
                    "method": row["method"],
                    "serves_source_outcome": None,
                    "evidence_role": "additional related module evidence",
                })

        # --- classification (documented rules, multi-signal) ----------------
        # Classification is CONCEPT-based: a gap requires absent academic
        # concepts (or an unmet cognitive depth), never absent words alone.
        reasons: list[str] = []
        if (
            module_evidence_strong
            and candidate_concept_support >= TERM_SUPPORT_STRONG
            and (
                (primary["similarity"] is not None
                 and primary["similarity"] >= CO_CANDIDATE_SIMILARITY_MIN)
                or primary["objective_bridge_to_matched_module"]
            )
        ):
            if cognitive_contradicted:
                status = STATUS_UNCERTAIN
                if bloom_conflict_is_artefact:
                    reasons.append(
                        "Topic and module evidence are strong and the academic "
                        "concepts of this target outcome are covered by the "
                        "source evidence set, but the stored inferred Bloom "
                        f"levels contradict (source B{primary['source_bloom_level']} "
                        f"vs target B{t.bloom_level}, S_cog={cognitive_primary}). "
                        "The source outcome text also contains a higher-order "
                        f"operation (highest verb level B{max_source_text_bloom}), "
                        "so the conflict is likely a first-verb lexicon artefact "
                        "rather than a missing competency; Bloom remains "
                        "inferred and never faculty-approved."
                    )
                else:
                    reasons.append(
                        "Topic and module evidence are strong and the academic "
                        "concepts of this target outcome are covered by the "
                        "source evidence set, but the inferred Bloom depths "
                        f"contradict (source B{primary['source_bloom_level']} vs "
                        f"target B{t.bloom_level}, S_cog={cognitive_primary}); "
                        "cognitive evidence is inferred, never faculty-approved."
                    )
            elif any(c["kind"] == "topic_conflict" for c in evidence_conflicts):
                status = STATUS_UNCERTAIN
                reasons.append(
                    "The academic concepts of this target outcome are covered by "
                    "the selected source outcome, but the module-level and "
                    "concept-level evidence disagree about which source outcome "
                    "carries it; the conflict is reported rather than hidden."
                )
                for c in evidence_conflicts:
                    if c["kind"] == "topic_conflict":
                        reasons.append(c["detail"])
            else:
                status = STATUS_LIKELY_COVERED
                reasons.append(
                    f"Module-level content evidence (target module "
                    f"{target_module.module_index} vs source module "
                    f"{best_chain['source_module_index'] if best_chain else '?'} = "
                    f"{best_chain['module_similarity'] if best_chain else 'n/a'}), "
                    f"concept support {candidate_concept_support:.2f} and source "
                    f"outcome {primary['source_outcome_code']} (similarity "
                    f"{primary['similarity']}) align."
                )
        elif concept_gap:
            status = STATUS_POSSIBLE_GAP
            reasons.append(
                "Possible gap: the academic CONCEPT "
                f"{', '.join(absent_concepts)} is absent from the entire source "
                "course corpus (all source outcomes, all source modules and the "
                "official course objectives); no source outcome evidence set "
                "covers it. Missing words alone never prove a gap — the "
                f"lexically absent words ({', '.join(absent_terms) or 'none'}) are "
                "reported as a diagnostic only."
            )
        elif depth_gap:
            status = STATUS_POSSIBLE_GAP
            reasons.append(
                "Possible gap: the target outcome requires the cognitive "
                f"operation level B{t.bloom_level}, while the highest level "
                f"demonstrated by any source outcome for the matching topic is "
                f"B{max_source_bloom}; the topic concepts are present but the "
                "required evaluative competency is not evidenced anywhere in "
                "the source course."
            )
        else:
            status = STATUS_UNCERTAIN
            if module_evidence_weak:
                reasons.append(
                    "Module-content evidence is weak or title-level only."
                )
            if cognitive_contradicted:
                reasons.append(
                    "Inferred Bloom depths contradict the topic evidence "
                    f"(S_cog={cognitive_primary}); Bloom is never faculty-approved."
                )
            if candidate_concept_support < TERM_SUPPORT_STRONG:
                reasons.append(
                    f"Only {candidate_concept_support:.2f} of the target's "
                    "academic concepts are supported by the best candidate's "
                    f"evidence set, while {len(present_concepts)} of "
                    f"{len(t_concepts)} concepts are present somewhere in the "
                    "source course corpus."
                )
            if absent_concepts and not concept_gap:
                reasons.append(
                    "Some concepts are not directly named in the source corpus "
                    f"({', '.join(absent_concepts)}), but the source evidence set "
                    "covers them at module level, so keyword absence alone is "
                    "not treated as a gap."
                )
            if not reasons:
                reasons.append(
                    "Evidence is incomplete or ambiguous across signals."
                )

        cosine_best = max(
            supporting, key=lambda row: row["similarity"] if row["similarity"] is not None else -1.0
        )
        if cosine_best["source_outcome_code"] != primary["source_outcome_code"]:
            reasons.append(
                "Note: the highest cosine match was "
                f"{cosine_best['source_outcome_code']} "
                f"({cosine_best['similarity']}), but topic/module evidence aligns "
                f"with {primary['source_outcome_code']}; a higher cosine alone is "
                "never treated as proof of coverage."
            )

        uncertainty_parts = [
            "Recommendations are AI-generated from imported syllabus text and "
            "are not expert-labelled.",
            "2026 target content is AI-reconstructed and provisional.",
            "Bloom levels are inferred by lexicon, never faculty-approved.",
            "Coverage decisions require faculty adjudication.",
        ]
        if status == STATUS_UNCERTAIN:
            uncertainty_parts.insert(0, "Signals disagree or evidence is partial.")
        if status == STATUS_POSSIBLE_GAP:
            uncertainty_parts.insert(
                0,
                "A documented absence of source support is not proof that a "
                "student lacks the competency.",
            )

        recommendations.append({
            "target_outcome_id": t.id,
            "target_outcome_code": t.outcome_code,
            "target_description": t.description,
            "target_page": t.source_page,
            "target_bloom_level": t.bloom_level,
            "target_bloom_inferred": bool(t.bloom_inferred),
            "recommendation": status,
            "label": RECOMMENDATION_LABEL,
            "disclaimer": RECOMMENDATION_DISCLAIMER,
            "provisional_warning": (
                "2026 target syllabus is an AI-reconstructed provisional draft — "
                "NOT university verified."
            ),
            "primary_source_outcome_id": primary["source_outcome_id"],
            "primary_source_outcome_code": primary["source_outcome_code"],
            "primary_source_basis": (
                "objective-bridged topic/module evidence"
                if primary["objective_bridge_to_matched_module"]
                else "module-chain evidence with cosine tie-break"
            ),
            "supporting_source_outcomes": primary_candidates,
            "supporting_source_modules": supporting_modules,
            "target_modules": target_modules_evidence,
            "target_module_index": target_module.module_index,
            "target_module_similarity": target_module_sim,
            "module_chain_similarity": (
                best_chain["module_similarity"] if best_chain else None
            ),
            "cosine_best_source_outcome_code": cosine_best["source_outcome_code"],
            "cosine_best_similarity": cosine_best["similarity"],
            "best_co_similarity": co_best,
            "term_support": {
                "target_terms": t_terms,
                "supported_terms": supported_terms,
                "absent_terms": absent_terms,
                "support_ratio": round(term_support_ratio, 4),
                "label": (
                    "lexical diagnostic only — a missing word never proves a "
                    "learning gap"
                ),
            },
            "concept_support": {
                "target_concepts": sorted(t_concepts),
                "supported_concepts": present_concepts,
                "absent_concepts": absent_concepts,
                "absent_words": absent_terms,
                "concept_support_ratio": round(candidate_concept_support, 4),
                "candidate_concept_support": round(candidate_concept_support, 4),
                "corpus_concept_support_ratio": (
                    round(len(present_concepts) / len(t_concepts), 4)
                    if t_concepts else 0.0
                ),
                "label": (
                    "academic-concept view — the basis of the gap decision; "
                    "word absence alone is never proof"
                ),
            },
            "absent_target_terms": absent_terms,
            "absent_target_concepts": absent_concepts,
            "evidence_conflicts": evidence_conflicts,
            "concept_gap": concept_gap,
            "depth_gap": depth_gap,
            "cognitive_evidence": {
                "source_bloom_level": primary["source_bloom_level"],
                "target_bloom_level": t.bloom_level,
                "source_bloom_inferred": bool(primary["source_bloom_inferred"]),
                "target_bloom_inferred": bool(t.bloom_inferred),
                "source_bloom_max_in_text": primary.get("source_bloom_max_in_text"),
                "target_bloom_max_in_text": target_max_text_bloom,
                "max_source_bloom_over_strong_candidates": max_source_bloom,
                "max_source_bloom_in_text_over_strong_candidates": max_source_text_bloom,
                "conflict_is_lexicon_artefact": bloom_conflict_is_artefact,
                "compatibility": cognitive_primary,
                "compatibility_best_across_candidates": cognitive_best,
                "compatible": bool(cognitive_compatible),
                "contradicted": bool(cognitive_contradicted),
                "bloom_status": "inferred_not_faculty_approved",
                "note": (
                    "Bloom levels are inferred by a verb lexicon — uncertain and "
                    "not faculty-approved. The stored level uses the FIRST "
                    "known verb in the text; the *_max_in_text values expose the "
                    "highest verb level present and are diagnostic only."
                ),
            },
            "rationale": " ".join(reasons),
            "uncertainty": " ".join(uncertainty_parts),
            "suggested_simulation_state": (
                "covered" if status == STATUS_LIKELY_COVERED else "unresolved"
            ),
            "approves_outcome": False,
            "awards_credit": False,
            "faculty_adjudication_pending": True,
            "source_provenance": "university_provided_2023",
            "target_provenance": "ai_reconstructed_provisional_2026",
            "source_authority_class": src_doc.authority_class,
            "target_authority_class": tgt_doc.authority_class,
            "source_sha256": src_doc.sha256,
            "target_sha256": tgt_doc.sha256,
            "source_page_count": src_doc.page_count,
            "target_page_count": tgt_doc.page_count,
        })

    # Cross-reference: what the analysis engine's Eq.3 layer stores for these
    # same target outcomes (human decision first, else AI-provisional). Purely
    # informational — it never changes the recommendation status above and
    # never writes covered_flag.
    eq3_by_outcome = _eq3_cross_reference(db, [t.id for t in tgt_outcomes])
    for row in recommendations:
        row["eq3_indicator"] = eq3_by_outcome.get(row["target_outcome_id"]) or {
            "eq3_indicator": "unresolved",
            "decision_source": "none",
            "similarity": None,
            "coverage_threshold": None,
            "human_covered_flag": None,
            "analysis_id": None,
            "note": (
                "No analysis run stored for this target outcome — Eq.3 has no "
                "indicator yet; the advisory label above stands alone and "
                "approves nothing."
            ),
        }
    return recommendations
