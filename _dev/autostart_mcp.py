# Launch helper: start Blender GUI with the blender-mcp bridge listening,
# so no manual "Connect" click is needed in the sidebar.
# Usage: blender.exe --python autostart_mcp.py
import bpy


def _start_mcp():
    try:
        import addon_utils
        addon_utils.enable("blender_mcp_addon", default_set=False)
    except Exception as e:
        print("[autostart] addon enable failed:", e)

    try:
        if not getattr(bpy.context.scene, "blendermcp_server_running", False):
            bpy.ops.blendermcp.start_server()
        print("[autostart] MCP server running:",
              bpy.context.scene.blendermcp_server_running)
        return None
    except Exception as e:
        print("[autostart] operator start failed, direct fallback:", e)

    # Fallback: drive the server class directly
    try:
        import sys
        mod = sys.modules.get("blender_mcp_addon")
        if mod is None:
            import importlib
            mod = importlib.import_module("blender_mcp_addon")
        if not hasattr(bpy.types, "blendermcp_server") or not bpy.types.blendermcp_server:
            bpy.types.blendermcp_server = mod.BlenderMCPServer(port=9876)
        if not bpy.types.blendermcp_server.running:
            bpy.types.blendermcp_server.start()
        print("[autostart] direct start, running:", bpy.types.blendermcp_server.running)
        return None
    except Exception as e:
        print("[autostart] direct start failed, retrying in 2s:", e)
        return 2.0


bpy.app.timers.register(_start_mcp, first_interval=1.5)
print("[autostart] MCP autostart timer registered")
