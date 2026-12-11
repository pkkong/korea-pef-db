-- E-3 step 2: allow the GP fund directory page (funds.html) in the GP public
-- read model. Not applied by the E-3 code handoff. Apply in an approved
-- operating step, then set GP_FUND_DIRECTORY=1 for the GP publication so the
-- page and its FUND tab are built and published together.
BEGIN;

ALTER TABLE public.gp_public_pages
    DROP CONSTRAINT IF EXISTS gp_public_pages_page_path_check;

ALTER TABLE public.gp_public_pages
    ADD CONSTRAINT gp_public_pages_page_path_check
    CHECK (
        page_path IN ('market.html', 'gps.html', 'funds.html')
        OR page_path ~ '^gp-[0-9]+\.html$'
        OR page_path ~ '^person-[0-9]+\.html$'
    );

COMMIT;
