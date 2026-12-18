#!/usr/bin/env python3
import sys
import ifcopenshell
import json

# Create an empty IFC file
ifc_file = ifcopenshell.file()

# Write to file
output_path = sys.argv[1] if len(sys.argv) > 1 else "output/model.ifc"
ifc_file.write(output_path)

# Write empty reconciliation.json
json_path = "output/reconciliation.json"
with open(json_path, "w") as f:
    json.dump({}, f)
