"""Probe entity_match behaviour on the exact WhatsApp regression cases."""
import json
import sys

sys.path.insert(0, r"C:\Users\HP\Desktop\Kyara AI assistant\kyara-backend")
import entity_match as em

print("=== case A: legacy tuple rows, query 'Panoti' ===")
rows = ["Panoti", "Ravi"]
d = em.resolve_universal("Panoti", rows, domain="whatsapp")
print(json.dumps({k: v for k, v in d.items() if k != "best"}, indent=1, default=str))

print("=== case B: legacy tuple rows, query 'called yesterday' ===")
d = em.resolve_universal("called yesterday", rows, domain="whatsapp")
print(json.dumps({k: v for k, v in d.items() if k != "best"}, indent=1, default=str))

print("=== case C: live chat-section candidates, query 'sohrab' ===")
cands = ["Sohrab", "Papa", "+91 62046 60410 (You)", "AKKU JOD_BROS"]
d = em.resolve_universal("sohrab", cands, domain="whatsapp")
print(json.dumps({k: v for k, v in d.items() if k != "best"}, indent=1, default=str))

print("=== case D: query 'sohrb' (typo) ===")
d = em.resolve_universal("sohrb", cands, domain="whatsapp")
print(json.dumps({k: v for k, v in d.items() if k != "best"}, indent=1, default=str))

print("=== case E: header verify, 'Sohrab' vs ['Sohrab'] ===")
d = em.resolve_entity("Sohrab", ["Sohrab"], domain="whatsapp_header")
print(d.confidence, d.best.label if d.best else None, d.reason)

print("=== case F: query 'physics wallah' against chat-section cands ===")
d = em.resolve_universal("physics wallah", cands, domain="whatsapp")
print(json.dumps({k: v for k, v in d.items() if k != "best"}, indent=1, default=str))
