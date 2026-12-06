-- 040: imported material must not be mislabeled as AI-extracted.
-- Historical imported units have no extraction_run_id and no model call; move
-- them to draft (the valid pre-review state) without changing provenance.
BEGIN;

UPDATE knowledge_units ku
SET review_state = 'draft', updated_at = now()
WHERE ku.provenance = 'imported'
  AND ku.review_state = 'ai_extracted'
  AND NOT EXISTS (
      SELECT 1 FROM knowledge_evidence e
      WHERE e.knowledge_unit_id = ku.id
        AND e.extraction_run_id IS NOT NULL
  );

COMMIT;
