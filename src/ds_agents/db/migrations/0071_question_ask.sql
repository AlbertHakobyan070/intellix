-- 0071_question_ask.sql (M7 Revision 14; ADR-0018 1.1): what a question asks, resolved once at creation
ALTER TABLE core.questions ADD COLUMN ask jsonb
    CHECK (ask IS NULL OR (jsonb_typeof(ask) = 'object' AND ask ->> 'kind' IN ('param', 'step_failed')));
