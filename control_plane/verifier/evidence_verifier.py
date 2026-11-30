"""Deterministic Evidence Verifier (docs/design_doc.md Section 4.1)."""

from control_plane.schemas import HypothesisDraft

_STRUCTURED_PREFIXES = ("met:", "dep:", "rb:", "dephealth:")


def _normalize(text: str) -> str:
    return " ".join(text.split()).lower()


class EvidenceVerifier:
    """Verifies that every hypothesis citation exists and matches retrieved evidence."""

    @staticmethod
    def verify_hypotheses(
        incident_id: int,
        hypotheses: list[HypothesisDraft],
        retrieved_evidence: dict[str, str],
    ) -> tuple[list[HypothesisDraft], list[str]]:
        """Validate all citations against retrieved_evidence.

        Returns (verified_hypotheses, failure_reasons).
        """
        verified: list[HypothesisDraft] = []
        failure_reasons: list[str] = []

        for hyp in hypotheses:
            if not hyp.citations:
                failure_reasons.append(
                    f"incident={incident_id} hypothesis={hyp.id}: no citations provided"
                )
                continue

            hyp_ok = True
            for citation in hyp.citations:
                ev_id = citation.evidence_id
                excerpt = citation.excerpt

                if ev_id not in retrieved_evidence:
                    failure_reasons.append(
                        f"incident={incident_id} hypothesis={hyp.id}: "
                        f"unknown evidence_id {ev_id!r}"
                    )
                    hyp_ok = False
                    continue

                content = retrieved_evidence[ev_id]
                if ev_id.startswith("log:"):
                    norm_excerpt = _normalize(excerpt)
                    norm_content = _normalize(content)
                    if not norm_excerpt or norm_excerpt not in norm_content:
                        failure_reasons.append(
                            f"incident={incident_id} hypothesis={hyp.id}: "
                            f"excerpt mismatch for {ev_id!r}"
                        )
                        hyp_ok = False
                elif ev_id.startswith(_STRUCTURED_PREFIXES):
                    if not excerpt.strip():
                        failure_reasons.append(
                            f"incident={incident_id} hypothesis={hyp.id}: "
                            f"empty excerpt for {ev_id!r}"
                        )
                        hyp_ok = False
                else:
                    failure_reasons.append(
                        f"incident={incident_id} hypothesis={hyp.id}: "
                        f"unsupported evidence prefix {ev_id!r}"
                    )
                    hyp_ok = False

            if hyp_ok:
                verified.append(hyp)

        return verified, failure_reasons
