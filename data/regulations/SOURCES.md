# Regulatory sources

PDFs are **not committed** (see `.gitignore`). `make docs` (`aml fetch-docs`) downloads the
public-domain FinCEN documents below. Files in this folder are indexed by `aml index`.

| File | Title | URL | Licence |
|---|---|---|---|
| `fincen_ctr_reference_guide.pdf` | FinCEN, *Notice to Customers: A CTR Reference Guide* (2009). Covers the CTR threshold and structuring. | https://www.fincen.gov/sites/default/files/shared/CTRPamphlet.pdf | US Government work, public domain (17 U.S.C. § 105) |
| `fincen_money_mule_advisory_2020.pdf` | FinCEN Advisory FIN-2020-A003, *Imposter Scams and Money Mule Schemes Related to COVID-19* (2020). Covers money-mule red flags (fan-in, pass-through). | https://www.fincen.gov/sites/default/files/advisory/2020-07-07/Advisory_%20Imposter_and_Money_Mule_COVID_19_508_FINAL.pdf | US Government work, public domain |
| `fincen_funnel_accounts_advisory_2014.pdf` | FinCEN Advisory FIN-2014-A005, *Funnel Accounts and TBML* (2014). Covers funnel-account red flags (many deposits in, rapid withdrawal). | https://www.fincen.gov/sites/default/files/advisory/FIN-2014-A005.pdf | US Government work, public domain |

## Optional (manual download, personal use only)

| Title | URL | Licence |
|---|---|---|
| FATF Recommendations (2012, as amended) | https://www.fatf-gafi.org/en/publications/Fatfrecommendations/Fatf-recommendations.html | © FATF/OECD, all rights reserved. Reproduction requires prior written permission, so do not commit it. The site blocks scripted downloads, so save the PDF from a browser as `fatf_recommendations.pdf`. |
| FFIEC BSA/AML Manual, Appendix F (red flags) | https://bsaaml.ffiec.gov/manual/Appendices/07 | US Government work. The site blocks scripted downloads; save it from a browser (print to PDF) as `ffiec_appendix_f_red_flags.pdf`. |

The eval set (`eval/rag_questions.jsonl`) is written against the three FinCEN documents only.
