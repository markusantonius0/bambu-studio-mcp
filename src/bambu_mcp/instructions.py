"""What the AI is told about this server, written for the printer and extras that are set up."""

from __future__ import annotations

from . import settings

SETUP = (
    "The printer isn't set up yet. Ask the user to open 'Setup and calibration' from the Start menu "
    "(Bambu Studio MCP), finish it, and then restart this app."
)


def build() -> str:
    from . import config, printers

    try:
        m = printers.chosen()
        if m is None:
            return SETUP
        nozzle = settings.load()["printer"]["nozzle"]
        defaults = f"process {config.DEFAULT_PROCESS}, filament {config.DEFAULT_FILAMENT}, {config.DEFAULT_PLATE}"
    except Exception as e:  # noqa: BLE001 - the server must still start, so the AI can say what's wrong
        return f"{SETUP} ({e})"
    how = "the bed moves front to back" if m.bed_moves_y else "the bed moves up and down"
    size = " x ".join(f"{v:g}" for v in (*m.bed_mm, m.height_mm))
    two = f" It has {m.nozzles} nozzles; set_temperature needs nozzle=1 to {m.nozzles} (Bambu Studio's order)." if m.nozzles > 1 else ""
    parts = [f"""\
Tools for the user's {m.name} ({nozzle} mm nozzle, {size} mm, {'enclosed' if m.enclosed else 'open frame'}, {how}) through Bambu Studio on this PC.{two}
Defaults: {defaults}.

To print a model:
1. analyze_model to see size and overhangs and pick an orientation (read_guide "Orientation").
2. slice_model with the chosen process, filament, plate and overrides. lookup_setting and read_guide
   explain setting keys. Say why you chose them (orientation, supports, brim, sequence).
3. Show the user the summary and preview, and get a clear yes to that exact job before anything is sent.
   Never send a print without that yes.
4. Right before starting: check_build_plate and look at the picture. The build plate must be on and
   empty. Then send_print(job, confirm_token, plate_check=<check_id>). If you can't see pictures, use
   ask_user_plate_check instead: the user looks and ticks it on this PC.

Printer: get_status, get_camera_frame, check_print, pause_and_hold, resume_print, set_temperature,
stop_print. stop_print (cancel) ONLY when the user asks for it in this conversation, never on your own
judgment. While watching a print: clear failure -> pause_and_hold and tell the user; unsure -> tell the
user and ask; fine -> nothing to report.
Only one program uses Bambu Studio at a time. "Busy" means the website, setup or another AI app is
using it: wait a moment and try again. If something is "off until checked", the user has to finish that
step in Setup and calibration.

MakerWorld (Bambu's model site): makerworld_search -> makerworld_model(id) for its print profiles ->
makerworld_download(id, profile_id), only for a model the user asked for or agreed to (it uses Studio's own
sign-in; never ask for the user's login) -> slice_model as its "next" says -> steps 3 and 4 above.
Never like, follow, boost, comment on or rate anything."""]
    if settings.feature("auto_eject"):
        parts.append("""\
Auto-eject (the user switched this on): a print ends by cooling the bed and pushing the part off the
front. slice_model adds it by default; pass eject="off" when the user says no for that print. Tell the user
with the summary that it's on, the extra minutes and its notes, or why it couldn't be added. Think about
the brim and short parts first (read_guide "Auto-eject"). The space in front of the printer must be clear.""")
    if settings.feature("bed_guard"):
        parts.append("""\
Bed guard (the user switched this on): a separate program that sets the bed back and resumes after the A1's
"Heatbed temperature malfunction". It also cancels and restarts a print stuck cleaning the nozzle tip before
its first layer, at most twice. get_status lists what it did as auto_actions: tell the user. Don't cancel
stuck starts yourself.""")
    if settings.feature("plug"):
        parts.append("""\
Power (smart plug): printer_power("on"/"off"/"restart"). Never while a print runs or is paused (the tool
refuses). Off and restart wait for the nozzle to cool below 50 C. A restart can clear an error such as a stuck
camera: do it on your own only when the printer is idle (automatic=True), and tell the user. If the printer
can't be reached it might still be printing: ask the user before user_confirmed=True.""")
    if settings.feature("collection"):
        parts.append(f"""\
Collection (the user switched this on): a finished MakerWorld print is added to their MakerWorld collection
"{settings.load()['collection_name']}". Say so when asking for the yes. When get_status shows makerworld_to_collect and the
printer is idle, call makerworld_collect_pending().""")
    return "\n\n".join(parts) + "\n"
