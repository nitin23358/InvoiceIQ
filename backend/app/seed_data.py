"""Synthetic procurement master data (vendors, purchase orders) used for the demo
and evaluation dataset. All companies, tax IDs and bank accounts are fictional."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

BUYER = {
    "name": "Kestrel Industries Pvt. Ltd.",
    "tax_id": "29AAACK1234F1Z5",
    "address": ["Plot 14, Peenya Industrial Area", "Bengaluru, Karnataka 560058"],
}

VENDORS = [
    # code, name, aliases, tax_id, status, bank_account, ifsc, email, currency, address, terms
    dict(code="V001", name="Sharma Office Supplies Pvt. Ltd.", aliases=["Sharma Office Supplies", "SOS Stationers"],
         tax_id="29AABCS1234A1Z1", status="APPROVED", bank_account="50100234567890", ifsc="HDFC0001234",
         email="billing@sharmaoffice.example", currency="INR",
         address=["22 MG Road, Ashok Nagar", "Bengaluru, Karnataka 560001"], terms=30),
    dict(code="V002", name="TechNova Solutions Pvt. Ltd.", aliases=["TechNova Solutions", "Technova"],
         tax_id="29AADCT5678B1Z2", status="APPROVED", bank_account="912020034567812", ifsc="UTIB0000456",
         email="accounts@technova.example", currency="INR",
         address=["4th Floor, Prestige Tech Park", "Bengaluru, Karnataka 560103"], terms=30),
    dict(code="V003", name="Bluewave Logistics LLP", aliases=["Bluewave Logistics", "Blue Wave Logistics"],
         tax_id="27AAKFB2345C1Z3", status="APPROVED", bank_account="345678901234", ifsc="ICIC0000789",
         email="invoices@bluewave.example", currency="INR",
         address=["Unit 9, Bhiwandi Logistics Hub", "Thane, Maharashtra 421302"], terms=15),
    dict(code="V004", name="Greenleaf Facility Services", aliases=["Greenleaf Facilities", "Greenleaf FM"],
         tax_id="29AAGFG3456D1Z4", status="APPROVED", bank_account="00112233445566", ifsc="SBIN0004567",
         email="billing@greenleaf.example", currency="INR",
         address=["17 Residency Road", "Bengaluru, Karnataka 560025"], terms=30),
    dict(code="V005", name="Precision Components India Pvt. Ltd.", aliases=["Precision Components", "PCI Pvt Ltd"],
         tax_id="33AABCP4567E1Z5", status="APPROVED", bank_account="60234567891", ifsc="KKBK0000987",
         email="ar@precisioncomp.example", currency="INR",
         address=["SIDCO Industrial Estate, Guindy", "Chennai, Tamil Nadu 600032"], terms=45),
    dict(code="V006", name="Apex Industrial Tools", aliases=["Apex Tools", "Apex Industrial"],
         tax_id="24AAFFA5678F1Z6", status="APPROVED", bank_account="1234509876", ifsc="BARB0VADODA",
         email="sales@apextools.example", currency="INR",
         address=["GIDC Makarpura", "Vadodara, Gujarat 390010"], terms=30),
    dict(code="V007", name="CloudPeak Software Inc.", aliases=["CloudPeak Software", "CloudPeak"],
         tax_id=None, status="APPROVED", bank_account="4401203344", ifsc=None,
         email="ar@cloudpeak.example", currency="USD",
         address=["500 Market Street, Suite 1200", "San Francisco, CA 94105, USA"], terms=30),
    dict(code="V008", name="Metro Electricals & Co.", aliases=["Metro Electricals", "Metro Electrical Co"],
         tax_id="29AAJFM6789G1Z7", status="APPROVED", bank_account="20987654321", ifsc="CNRB0001122",
         email="accounts@metroelec.example", currency="INR",
         address=["45 SP Road", "Bengaluru, Karnataka 560002"], terms=30),
    dict(code="V009", name="Sunrise Packaging Industries", aliases=["Sunrise Packaging", "Sunrise Pack"],
         tax_id="06AALFS7890H1Z8", status="APPROVED", bank_account="77889900112", ifsc="PUNB0123400",
         email="billing@sunrisepack.example", currency="INR",
         address=["Sector 37, Industrial Area", "Gurugram, Haryana 122001"], terms=30),
    dict(code="V010", name="Orbit Print Media", aliases=["Orbit Printers", "Orbit Print"],
         tax_id="29AAKFO8901J1Z9", status="APPROVED", bank_account="55667788990", ifsc="IDIB000B123",
         email="accounts@orbitprint.example", currency="INR",
         address=["12 Lalbagh Road", "Bengaluru, Karnataka 560027"], terms=30),
    dict(code="V011", name="Vertex Safety Equipment", aliases=["Vertex Safety"],
         tax_id="29AAVFV9012K1Z1", status="PENDING", bank_account="99001122334", ifsc="YESB0000321",
         email="sales@vertexsafety.example", currency="INR",
         address=["Bommasandra Industrial Area", "Bengaluru, Karnataka 560099"], terms=30),
    dict(code="V012", name="Delta Chemicals Ltd.", aliases=["Delta Chemicals"],
         tax_id="24AABCD0123L1Z2", status="BLOCKED", bank_account="31415926535", ifsc="HDFC0009999",
         email="ar@deltachem.example", currency="INR",
         address=["Ankleshwar GIDC", "Bharuch, Gujarat 393002"], terms=30),
]


def _l(code, desc, qty, price, tax="18"):
    return dict(item_code=code, description=desc, quantity=Decimal(str(qty)), unit_price=Decimal(str(price)),
                tax_rate=Decimal(tax))


_COMPONENTS = [
    ("PCI-1001", "Hex bolt M8 x 40 zinc plated", 500, "4.20"),
    ("PCI-1002", "Hex nut M8 zinc plated", 500, "1.10"),
    ("PCI-1003", "Flat washer M8", 1000, "0.45"),
    ("PCI-1004", "Spring washer M8", 1000, "0.60"),
    ("PCI-1010", "Bearing 6204-2RS", 120, "185.00"),
    ("PCI-1011", "Bearing 6205-2RS", 80, "210.00"),
    ("PCI-1020", "Aluminium spacer 12mm", 400, "9.50"),
    ("PCI-1021", "Aluminium spacer 20mm", 400, "11.75"),
    ("PCI-1030", "Shaft coupling 19mm", 60, "340.00"),
    ("PCI-1031", "Shaft coupling 24mm", 40, "395.00"),
    ("PCI-1040", "O-ring kit nitrile", 50, "260.00"),
    ("PCI-1041", "Gasket sheet 1mm", 30, "480.00"),
    ("PCI-1050", "Linear guide rail 500mm", 20, "1450.00"),
    ("PCI-1051", "Linear bearing block", 40, "690.00"),
    ("PCI-1060", "Timing belt HTD 5M", 25, "520.00"),
    ("PCI-1061", "Timing pulley 30T", 25, "410.00"),
    ("PCI-1070", "Proximity sensor M12", 30, "875.00"),
    ("PCI-1071", "Limit switch roller", 30, "330.00"),
    ("PCI-1080", "Pneumatic fitting 8mm", 200, "48.00"),
    ("PCI-1081", "PU tubing 8mm (m)", 300, "22.00"),
    ("PCI-1090", "Cable gland PG9", 150, "18.50"),
    ("PCI-1091", "Cable tie 200mm (pack)", 60, "95.00"),
    ("PCI-1095", "Grease cartridge EP2", 24, "310.00"),
    ("PCI-1099", "Machine leveling pad", 16, "620.00"),
]

PURCHASE_ORDERS = [
    dict(po="PO-2026-0101", vendor="V001", issue=date(2026, 10, 1), expiry=date(2027, 3, 31), status="OPEN",
         desc="Office consumables - Q4", lines=[
             _l("SOS-A4-75", "A4 copier paper 75gsm (ream)", 50, "280.00"),
             _l("SOS-TN-88", "Toner cartridge 88A", 10, "3450.00"),
             _l("SOS-PN-10", "Ball pen blue (box of 10)", 40, "120.00")]),
    dict(po="PO-2026-0102", vendor="V001", issue=date(2026, 9, 15), expiry=date(2027, 3, 31), status="OPEN",
         desc="Ergonomic chairs for design studio", lines=[_l("SOS-CH-ERG", "Ergonomic mesh office chair", 12, "8500.00")]),
    dict(po="PO-2026-0103", vendor="V002", issue=date(2026, 10, 5), expiry=date(2027, 3, 31), status="OPEN",
         desc="Laptops for new joiners", lines=[
             _l("TN-LT-14P", "Laptop 14in i7 16GB 512GB", 5, "72000.00"),
             _l("TN-DK-USB", "USB-C docking station", 5, "9500.00")]),
    dict(po="PO-2026-0104", vendor="V002", issue=date(2026, 9, 1), expiry=date(2027, 8, 31), status="OPEN",
         desc="Annual IT support and maintenance contract", lines=[
             _l("TN-AMC-26", "Annual IT support and maintenance (AMC) FY26-27", 1, "120000.00")]),
    dict(po="PO-2026-0105", vendor="V003", issue=date(2026, 10, 10), expiry=date(2027, 1, 31), status="OPEN",
         desc="FTL freight Mumbai to Bengaluru", lines=[
             _l("BW-FTL-MB", "Full truck load freight Mumbai to Bengaluru", 4, "38000.00", "12")]),
    dict(po="PO-2026-0106", vendor="V003", issue=date(2026, 10, 12), expiry=date(2027, 1, 31), status="OPEN",
         desc="FTL freight Chennai to Bengaluru", lines=[
             _l("BW-FTL-CB", "Full truck load freight Chennai to Bengaluru", 4, "36500.00", "12")]),
    dict(po="PO-2026-0107", vendor="V003", issue=date(2026, 10, 1), expiry=date(2026, 12, 31), status="OPEN",
         desc="Warehousing Q4", lines=[_l("BW-WH-Q4", "Warehouse storage (per month)", 3, "45000.00")]),
    dict(po="PO-2026-0108", vendor="V004", issue=date(2026, 9, 25), expiry=date(2027, 3, 31), status="OPEN",
         desc="Housekeeping services Oct-Dec", lines=[_l("GL-HK-M", "Housekeeping services (monthly)", 3, "85000.00")]),
    dict(po="PO-2026-0109", vendor="V004", issue=date(2026, 10, 20), expiry=date(2027, 3, 31), status="OPEN",
         desc="Pest control", lines=[_l("GL-PC-01", "Quarterly pest control treatment", 1, "18000.00")]),
    dict(po="PO-2026-0110", vendor="V005", issue=date(2026, 10, 2), expiry=date(2027, 3, 31), status="OPEN",
         desc="Machined brackets", lines=[
             _l("PCI-BR-220", "CNC machined bracket type A", 400, "42.50"),
             _l("PCI-BR-221", "CNC machined bracket type B", 300, "56.00")]),
    dict(po="PO-2026-0111", vendor="V005", issue=date(2026, 10, 8), expiry=date(2027, 3, 31), status="OPEN",
         desc="Maintenance spares kit", lines=[_l(c, d, q, p) for c, d, q, p in _COMPONENTS]),
    dict(po="PO-2026-0112", vendor="V006", issue=date(2026, 10, 3), expiry=date(2027, 3, 31), status="OPEN",
         desc="Power tools", lines=[
             _l("APX-DR-13", "Cordless drill 13mm 18V", 10, "6800.00"),
             _l("APX-TW-SET", "Torque wrench set 1/2in", 5, "12400.00")]),
    dict(po="PO-2026-0113", vendor="V006", issue=date(2026, 10, 6), expiry=date(2027, 3, 31), status="OPEN",
         desc="Hand tool kits", lines=[_l("APX-HTK-52", "Hand tool kit 52 piece", 20, "2950.00")]),
    dict(po="PO-2026-0114", vendor="V007", issue=date(2026, 10, 1), expiry=date(2027, 9, 30), status="OPEN",
         currency="USD", desc="Analytics platform licences", lines=[
             _l("CP-ENT-SEAT", "CloudPeak Analytics Enterprise seat (annual)", 25, "480.00", "0")]),
    dict(po="PO-2026-0115", vendor="V005", issue=date(2026, 9, 20), expiry=date(2027, 3, 31), status="OPEN",
         desc="CNC machining services - blanket PO", lines=[
             _l("PCI-SVC-CNC", "CNC machining services (per hour)", 400, "212.50")]),
    dict(po="PO-2026-0116", vendor="V007", issue=date(2026, 10, 15), expiry=date(2027, 3, 31), status="OPEN",
         currency="USD", desc="Implementation services", lines=[
             _l("CP-PS-HR", "Professional services (hour)", 40, "150.00", "0")]),
    dict(po="PO-2026-0117", vendor="V008", issue=date(2026, 10, 4), expiry=date(2027, 3, 31), status="OPEN",
         desc="Lighting retrofit materials", lines=[
             _l("ME-LED-60", "LED panel light 2x2 40W", 60, "1250.00"),
             _l("ME-CB-25", "Copper cable 2.5 sq mm (90m roll)", 20, "2800.00")]),
    dict(po="PO-2026-0118", vendor="V008", issue=date(2026, 10, 1), expiry=date(2027, 3, 31), status="OPEN",
         desc="Electrical maintenance", lines=[_l("ME-MNT-Q", "Electrical preventive maintenance - quarterly", 2, "45000.00")]),
    dict(po="PO-2026-0119", vendor="V009", issue=date(2026, 10, 7), expiry=date(2027, 3, 31), status="OPEN",
         desc="Corrugated boxes", lines=[_l("SP-CB-5P", "5-ply corrugated box 18x12x12", 5000, "18.50")]),
    dict(po="PO-2026-0120", vendor="V009", issue=date(2026, 10, 9), expiry=date(2027, 3, 31), status="OPEN",
         desc="Stretch film", lines=[_l("SP-SF-23", "Stretch film roll 23 micron", 200, "340.00")]),
    dict(po="PO-2026-0121", vendor="V010", issue=date(2026, 10, 11), expiry=date(2027, 3, 31), status="OPEN",
         desc="Marketing print collateral", lines=[
             _l("OPM-BR-A4", "Brochure A4 tri-fold 170gsm", 10000, "6.80"),
             _l("OPM-BN-6x3", "Flex banner 6x3 ft", 20, "1500.00")]),
    dict(po="PO-2026-0122", vendor="V011", issue=date(2026, 10, 14), expiry=date(2027, 3, 31), status="OPEN",
         desc="Safety helmets", lines=[_l("VS-HM-01", "Safety helmet ratchet type", 100, "450.00")]),
    dict(po="PO-2026-0123", vendor="V012", issue=date(2026, 8, 1), expiry=date(2027, 1, 31), status="OPEN",
         desc="Industrial solvent", lines=[_l("DC-SOL-IPA", "Isopropyl alcohol 99% (litre)", 200, "310.00")]),
    dict(po="PO-2026-0124", vendor="V001", issue=date(2026, 4, 1), expiry=date(2026, 6, 30), status="CLOSED",
         desc="Office consumables - Q2 (closed)", lines=[_l("SOS-A4-75", "A4 copier paper 75gsm (ream)", 60, "275.00")]),
    dict(po="PO-2026-0125", vendor="V004", issue=date(2026, 4, 1), expiry=date(2026, 9, 30), status="OPEN",
         desc="Garden maintenance Apr-Sep", lines=[_l("GL-GM-M", "Landscape and garden maintenance (monthly)", 6, "22000.00")]),
    dict(po="PO-2026-0126", vendor="V002", issue=date(2026, 10, 18), expiry=date(2027, 3, 31), status="OPEN",
         desc="Network switches", lines=[_l("TN-SW-24", "24-port managed gigabit switch", 4, "28500.00")]),
    dict(po="PO-2026-0127", vendor="V010", issue=date(2026, 10, 21), expiry=date(2027, 3, 31), status="OPEN",
         desc="Business cards", lines=[_l("OPM-VC-100", "Visiting cards 350gsm matte (box of 100)", 50, "350.00")]),
    dict(po="PO-2026-0128", vendor="V008", issue=date(2026, 10, 25), expiry=date(2027, 6, 30), status="OPEN",
         desc="Rooftop solar installation phase 1", lines=[_l("ME-SOL-P1", "Rooftop solar installation - phase 1 (turnkey)", 1, "550000.00")]),
]


def po_total(po: dict) -> Decimal:
    total = Decimal(0)
    for ln in po["lines"]:
        sub = ln["quantity"] * ln["unit_price"]
        total += sub + (sub * ln["tax_rate"] / 100).quantize(Decimal("0.01"))
    return total.quantize(Decimal("0.01"))
