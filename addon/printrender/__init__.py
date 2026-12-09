"""print-render: fotorealistische Renderings von FDM-Drucken aus Bambu-.3mf.

Die Kernmodule (threemf, gcode, materials) brauchen kein bpy und laufen auch mit
normalem Python. Blender-Teile (Geometrie, Szene, Panel) kommen in späteren Meilensteinen.
"""
bl_info = {
    "name": "print-render",
    "author": "print-render",
    "version": (0, 1, 0),
    "blender": (4, 2, 0),
    "location": "View3D > Sidebar > print-render",
    "description": "Fotorealistische Renderings von FDM-Drucken aus Bambu-3MF",
    "category": "Render",
}


def register():   # Panel folgt in Meilenstein 8
    pass


def unregister():
    pass
