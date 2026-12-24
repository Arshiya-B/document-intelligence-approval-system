# Test pack: expected results

Upload each PNG in the reviewer UI sidebar (Upload invoice -> Process upload).

| File | Expected |
|---|---|
| 1_clean_known_vendor.png | AUTO_APPROVE: every check passes, total under $5,000 |
| 2_ambiguous_date.png | NEEDS_REVIEW: AMBIGUOUS_DATE (05/03/2026 = 5 March or 3 May); nothing else wrong |
| 3_impossible_date_word_qty.png | NEEDS_REVIEW: date 35/03/2026 impossible; quantity 'two' is a word |
| 4_crypto_corrupted_qr.png | NEEDS_REVIEW at controller: crypto payment blocked, QR code undecodable, transaction id truncated |
| 5_bank_changed_valid_qr.png | NEEDS_REVIEW at controller: bank account differs from master; QR decodes fine (passes) |
| 6_lines_dont_add_up.png | NEEDS_REVIEW: subtotal printed is $100 more than the lines add up to |
| 7_unknown_vendor_no_po.png | NEEDS_REVIEW at ap_manager: vendor not in master, no PO |
