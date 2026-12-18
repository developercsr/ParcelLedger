-- ParcelLedger: Fixture Merchants & Shipments for Ordered Manual UI/API Testing
-- Safe to re-run (uses ON CONFLICT DO NOTHING).
-- Run before uploading fixtures/test001.json .. fixtures/test005.json in order.

BEGIN;

INSERT INTO merchants (merchant_id, name, created_at) VALUES
    ('M-FIX-01', 'Fixture Merchant 01', TIMESTAMPTZ '2026-06-01 00:00:00+00'),
    ('M-FIX-02', 'Fixture Merchant 02', TIMESTAMPTZ '2026-06-01 00:00:00+00'),
    ('M-FIX-03', 'Fixture Merchant 03', TIMESTAMPTZ '2026-06-01 00:00:00+00')
ON CONFLICT (merchant_id) DO NOTHING;

INSERT INTO shipments (
    parcel_id,
    merchant_id,
    promised_at,
    shipping_fee_paise,
    current_status,
    actual_delivered_at,
    delivery_event_id,
    net_credit_paise,
    updated_at
) VALUES
    -- Worked example parcel (fee ₹200.00 = 20000 paise, promised 1 June 10:00Z)
    ('P-FIX-001', 'M-FIX-01', TIMESTAMPTZ '2026-06-01 10:00:00+00', 20000, 'PENDING', NULL, NULL, 0, TIMESTAMPTZ '2026-06-01 00:00:00+00'),
    -- Exact 2h00m00s boundary -> 0%
    ('P-FIX-002', 'M-FIX-01', TIMESTAMPTZ '2026-06-01 10:00:00+00', 10000, 'PENDING', NULL, NULL, 0, TIMESTAMPTZ '2026-06-01 00:00:00+00'),
    -- 2h00m01s boundary -> 10% (+1000 paise)
    ('P-FIX-003', 'M-FIX-01', TIMESTAMPTZ '2026-06-01 10:00:00+00', 10000, 'PENDING', NULL, NULL, 0, TIMESTAMPTZ '2026-06-01 00:00:00+00'),
    -- Exact 24h00m00s boundary -> 10% (+1000 paise)
    ('P-FIX-004', 'M-FIX-01', TIMESTAMPTZ '2026-06-01 10:00:00+00', 10000, 'PENDING', NULL, NULL, 0, TIMESTAMPTZ '2026-06-01 00:00:00+00'),
    -- 24h00m01s boundary -> 25% (+2500 paise), later reversed by +2h00m00s scan
    ('P-FIX-005', 'M-FIX-02', TIMESTAMPTZ '2026-06-01 10:00:00+00', 10000, 'PENDING', NULL, NULL, 0, TIMESTAMPTZ '2026-06-01 00:00:00+00'),
    -- Half-up rounding test (fee 105 paise -> 10% = 10.5 -> 11 paise) + missing intermediate scans
    ('P-FIX-006', 'M-FIX-02', TIMESTAMPTZ '2026-06-01 10:00:00+00', 105, 'PENDING', NULL, NULL, 0, TIMESTAMPTZ '2026-06-01 00:00:00+00'),
    -- Same-second tie-breaker (EV-FIX-07-A vs EV-FIX-07-B) + late earlier delivery
    ('P-FIX-007', 'M-FIX-02', TIMESTAMPTZ '2026-06-01 10:00:00+00', 20000, 'PENDING', NULL, NULL, 0, TIMESTAMPTZ '2026-06-01 00:00:00+00'),
    -- Undelivered parcel across test001-002 (PICKED_UP -> DELIVERY_FAILED -> IN_TRANSIT), delivered in test003
    ('P-FIX-008', 'M-FIX-02', TIMESTAMPTZ '2026-06-01 10:00:00+00', 30000, 'PENDING', NULL, NULL, 0, TIMESTAMPTZ '2026-06-01 00:00:00+00'),
    -- Early delivery + subsequent scan must not reopen delivery + nested metadata
    ('P-FIX-009', 'M-FIX-03', TIMESTAMPTZ '2026-06-01 10:00:00+00', 50000, 'PENDING', NULL, NULL, 0, TIMESTAMPTZ '2026-06-01 00:00:00+00'),
    -- Untouched parcel with zero scans (remains PENDING with 0 net credit)
    ('P-FIX-010', 'M-FIX-03', TIMESTAMPTZ '2026-06-01 10:00:00+00', 40000, 'PENDING', NULL, NULL, 0, TIMESTAMPTZ '2026-06-01 00:00:00+00')
ON CONFLICT (parcel_id) DO NOTHING;

COMMIT;
