import xml.etree.ElementTree as ET
import csv
import json
import re
import math
import sys
import argparse
from datetime import datetime, timezone

REPO_URL = "https://" + "github.com" + "/Arthurdubois-dev/eu-cbam-2027-preflight"
CHECKOUT_URL = "https://" + "gumroad.com" + "/l/eu-cbam-2027-pro-pack"
CONTACT_EMAIL = "arthurdubois.work@gmail.com"

CN_RE = re.compile(r"^\d{8}$")
EORI_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{1,15}$")

SECTOR_BENCHMARKS = {
    "72": ("Iron & Steel", 1.370),
    "73": ("Iron & Steel Articles", 1.370),
    "76": ("Aluminium", 1.514),
    "25": ("Cement", 0.766),
    "31": ("Fertilisers", 1.619),
    "28": ("Hydrogen / Chemicals", 6.840),
    "27": ("Electricity", 0.000),
}

def strip_ns(tag):
    return tag.split("}", 1)[-1] if "}" in tag else tag

def safe_parse_xml(xml_path):
    with open(xml_path, "rb") as f:
        raw = f.read()
    head = raw[:4096].upper()
    if b"<!DOCTYPE" in head or b"<!ENTITY" in head:
        raise ValueError("XXE_SECURITY_BLOCK: <!DOCTYPE> or <!ENTITY> declarations are strictly forbidden.")
    return ET.fromstring(raw)

def evaluate_cbam_line(sku_id, cn_code, net_mass_t, specific_see, year=2026, ets_price=78.50, carbon_paid=0.0, markup_pct=10.0):
    issues = []
    cn_clean = (cn_code or "").strip()
    if not CN_RE.match(cn_clean):
        issues.append({"code": "INVALID_8DIGIT_CN_CODE", "detail": f"CN code '{cn_clean}' must be exactly 8 digits."})

    chapter = cn_clean[:2]
    sector_name, benchmark = SECTOR_BENCHMARKS.get(chapter, ("Other CBAM Annex I", 1.370))
    cbam_factor = 0.95 if int(year) >= 2027 else 0.975

    eff_see = round(specific_see * (1.0 + markup_pct / 100.0), 4)
    gross_em = round(net_mass_t * eff_see, 3)
    free_alloc = round(net_mass_t * benchmark * cbam_factor, 3)
    net_em = round(max(0.0, gross_em - free_alloc), 3)
    net_certs = math.ceil(net_em)
    eff_price = max(0.0, ets_price - carbon_paid)
    cert_cost_eur = round(net_certs * eff_price, 2)
    q1_floor_certs = math.ceil(net_certs * 0.5)

    return {
        "sku_id": sku_id,
        "cn_code": cn_clean,
        "sector": sector_name,
        "net_mass_tonnes": round(net_mass_t, 3),
        "effective_see_tco2_per_t": eff_see,
        "gross_embedded_emissions_tco2e": gross_em,
        "free_allocation_deduction_tco2e": free_alloc,
        "net_cbam_certificates": net_certs,
        "march_31_2027_50pct_floor_certs": q1_floor_certs,
        "estimated_certificate_cost_eur": cert_cost_eur,
        "issues": issues
    }

def parse_cbam_xml(xml_path, year, ets_price, markup_pct):
    root = safe_parse_xml(xml_path)
    lines = []
    global_issues = []

    eori_found = []
    for elem in root.iter():
        if strip_ns(elem.tag) in ("EORI", "DeclarantEORI", "ImporterEORI"):
            val = (elem.text or "").strip().upper()
            if val:
                eori_found.append(val)
                if not EORI_RE.match(val):
                    global_issues.append({"code": "INVALID_EU_EORI", "detail": f"EORI '{val}' does not match EU format (2-letter country + up to 15 alphanumeric chars)."})

    goods_nodes = [e for e in root.iter() if strip_ns(e.tag) in ("ImportedGood", "GoodsItem", "ShipmentLine")]
    if not goods_nodes:
        global_issues.append({"code": "NO_GOODS_ITEMS", "detail": "No ImportedGood / GoodsItem elements found in CBAM XML."})

    for idx, node in enumerate(goods_nodes, 1):
        data = {strip_ns(c.tag): (c.text or "").strip() for c in node.iter()}
        sku = data.get("SKU") or data.get("ItemNumber") or f"CBAM-LINE-{idx:03d}"
        cn = data.get("CNCode") or data.get("CombinedNomenclature") or ""
        mass = float(data.get("NetMassTonnes") or data.get("NetMass") or 0.0)
        see = float(data.get("SpecificEmbeddedEmissions") or data.get("DirectEmissions") or 0.0)
        c_paid = float(data.get("CarbonPricePaidEUR") or 0.0)
        lines.append(evaluate_cbam_line(sku, cn, mass, see, year=year, ets_price=ets_price, carbon_paid=c_paid, markup_pct=markup_pct))

    return lines, global_issues, eori_found

def main():
    parser = argparse.ArgumentParser(description="EU CBAM Definitive Regime (Reg. 2023/956) & Feb 1, 2027 Certificate Pre-Flight CLI")
    parser.add_argument("input_file", help="Path to CBAM XML or CSV shipment file")
    parser.add_argument("--year", type=int, default=2026, help="Import year (2026=97.5% free alloc, 2027=95.0% free alloc)")
    parser.add_argument("--ets-price", type=float, default=78.50, help="EU ETS weekly reference price in EUR/tCO2 (default: 78.50)")
    parser.add_argument("--markup-pct", type=float, default=10.0, help="Default value markup %% if unverified (default: 10.0)")
    parser.add_argument("--csv-out", default="", help="Optional path to output UTF-8-SIG CSV audit report")
    parser.add_argument("--json", action="store_true", help="Output JSON report")
    args = parser.parse_args()

    global_issues = []
    eori_list = []
    try:
        if args.input_file.lower().endswith(".xml"):
            lines, global_issues, eori_list = parse_cbam_xml(args.input_file, args.year, args.ets_price, args.markup_pct)
        else:
            lines = []
            with open(args.input_file, "r", encoding="utf-8-sig") as f:
                for idx, r in enumerate(csv.DictReader(f), 1):
                    lines.append(evaluate_cbam_line(
                        sku_id=(r.get("sku_id") or f"CBAM-LINE-{idx:03d}").strip(),
                        cn_code=(r.get("cn_code") or "").strip(),
                        net_mass_t=float(r.get("net_mass_tonnes") or 0.0),
                        specific_see=float(r.get("specific_see") or 0.0),
                        year=args.year,
                        ets_price=args.ets_price,
                        carbon_paid=float(r.get("carbon_paid_eur") or 0.0),
                        markup_pct=args.markup_pct
                    ))
    except ValueError as ve:
        print(f"[SECURITY ERROR] {ve}", file=sys.stderr)
        sys.exit(2)

    total_mass = round(sum(x["net_mass_tonnes"] for x in lines), 3)
    de_minimis_exempt = total_mass <= 50.0
    if de_minimis_exempt:
        for x in lines:
            x["net_cbam_certificates"] = 0
            x["march_31_2027_50pct_floor_certs"] = 0
            x["estimated_certificate_cost_eur"] = 0.0

    total_certs = sum(x["net_cbam_certificates"] for x in lines)
    total_q1_certs = sum(x["march_31_2027_50pct_floor_certs"] for x in lines)
    total_cost_eur = round(sum(x["estimated_certificate_cost_eur"] for x in lines), 2)
    all_issues = global_issues + [iss for x in lines for iss in x["issues"]]

    if args.csv_out:
        fieldnames = ["sku_id", "cn_code", "sector", "net_mass_tonnes", "effective_see_tco2_per_t", "gross_embedded_emissions_tco2e", "free_allocation_deduction_tco2e", "net_cbam_certificates", "march_31_2027_50pct_floor_certs", "estimated_certificate_cost_eur"]
        with open(args.csv_out, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            for x in lines:
                writer.writerow({k: x[k] for k in fieldnames})

    if args.json:
        print(json.dumps({
            "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            "import_year": args.year,
            "declarant_eori": eori_list,
            "cumulative_mass_tonnes": total_mass,
            "de_minimis_50t_exempt": de_minimis_exempt,
            "total_net_cbam_certificates": total_certs,
            "march_31_2027_50pct_holding_floor_certs": total_q1_certs,
            "total_certificate_liability_eur": total_cost_eur,
            "validation_issues": all_issues,
            "lines": lines,
            "pro_pack_url": CHECKOUT_URL,
            "contact": CONTACT_EMAIL
        }, indent=2))
    else:
        print("=" * 78)
        print(f"EU CBAM DEFINITIVE REGIME PRE-FLIGHT (REG. 2023/956) | YEAR {args.year} | FEB 1, 2027 GATE")
        print(f"Cumulative Mass: {total_mass:,.2f} t ({'EXEMPT <=50t' if de_minimis_exempt else 'IN SCOPE >50t'}) | Net Certs: {total_certs} | Cost: EUR {total_cost_eur:,.2f}")
        print(f"March 31, 2027 >=50% YTD Holding Floor: {total_q1_certs} Certificates")
        print("=" * 78)
        for iss in all_issues:
            print(f"[ERROR] {iss['code']}: {iss['detail']}")
        for x in lines:
            print(f"[{x['sku_id']}] CN {x['cn_code']} ({x['sector']}) | Mass: {x['net_mass_tonnes']}t | Net Certs: {x['net_cbam_certificates']} | Est: EUR {x['estimated_certificate_cost_eur']:,.2f}")
        print("-" * 78)
        print(f"EU CBAM 2027 Pro Pack (Multi-SKU CSV-to-CBAM XML + Fixtures + CI YAML, $29): {CHECKOUT_URL}")
        print(f"Repo: {REPO_URL} | Support: {CONTACT_EMAIL}")
        print("=" * 78)

    sys.exit(1 if all_issues else 0)

if __name__ == "__main__":
    main()

