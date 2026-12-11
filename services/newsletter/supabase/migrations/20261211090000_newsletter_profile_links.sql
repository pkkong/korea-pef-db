-- E-3: verified sibling links of a Brief article (GP/LP profiles, LP program
-- detail). The Brief build decides every link (newsletter_entity_tags.py);
-- the app only shows what it stores. Nullable on purpose: the sync merge
-- (jsonb_populate_recordset) writes NULL for a payload without the key, and
-- the app reads NULL as "no links".
--
-- Not applied by the E-3 code handoff. Apply in an approved operating step,
-- then run `Sync newsletter Supabase read model` once. Until then the sync
-- client's `profile_links` key is ignored and the app shows plain tags.
BEGIN;

ALTER TABLE public.newsletter_articles
    ADD COLUMN IF NOT EXISTS profile_links JSONB DEFAULT '{}'::jsonb;

-- Same definition as 20260616090000_newsletter_read_model.sql with the new
-- column appended (CREATE OR REPLACE VIEW may only add trailing columns).
CREATE OR REPLACE VIEW public.newsletter_public_issue_articles
WITH (security_invoker = true)
AS
SELECT
    issue.issue_date,
    COALESCE(issue.visible_date, issue.issue_date::TEXT) AS visible_date,
    issue.basis,
    issue.status AS issue_status,
    issue.article_count,
    issue.published_at,
    issue_article.rank,
    issue_article.section_order,
    article.article_id,
    article.normalized_url,
    article.source_url,
    article.source_domain,
    article.publisher,
    article.title,
    article.published_at AS article_published_at,
    article.summary_text,
    article.summary_lines,
    article.section,
    article.sub_category,
    article.raw_section,
    article.source_icon_url,
    article.source_icon_style,
    article.tag_version,
    article.gp_names,
    article.lp_names,
    article.search_terms,
    article.profile_links
FROM public.newsletter_issue_articles issue_article
JOIN public.newsletter_issues issue
  ON issue.issue_date = issue_article.issue_date
JOIN public.newsletter_articles article
  ON article.article_id = issue_article.article_id
WHERE issue.status = 'published';

GRANT SELECT ON public.newsletter_public_issue_articles TO anon, authenticated;

COMMIT;
