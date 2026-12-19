#!/usr/bin/env python3
import sys
import json
import ifcopenshell


def create_empty_ifc(path):
    """Create a minimal empty IFC file at the given path."""
    ifc_file = ifcopenshell.file()
    ifc_file.write(path)


def create_reconciliation_json(path):
    """Create an empty reconciliation JSON file."""
    with open(path, 'w', encoding='utf-8') as f:
        json.dump({}, f, ensure_ascii=False, indent=2)


def main():
    ifc_path = sys.argv[1] if len(sys.argv) > 1 else "output/model.ifc"
    recon_path = "output/reconciliation.json"
    create_empty_ifc(ifc_path)
    create_reconciliation_json(recon_path)

if __name__ == "__main__":
    main()
