"""Tofu's version, and where new versions are published.

VERSION is bumped for each release (build_installer.bat stamps it into the
installer). UPDATE_REPO is the GitHub repository ("owner/name") whose Releases
carry the installers - Tofu checks it once a day and offers the new version.
Leave it empty to turn the check off for builds you don't publish; people can
also point it elsewhere with the "update_repo" setting.
"""

VERSION = "1.1.15"     # 1.1.15: SteamCMD installs judged by what SteamCMD says (not its exit code); no
#               server of an install starts while it updates; scheduled and automatic updates wait for
#               every ARK map to be empty; failed automatic updates wait hours; Vintage Story updates
#               put the old version back on a failure; 7 Days to Die stops wait for the world to load;
#               hand-picked ports checked; Discord's Start ARK starts only the maps it shows
#        1.1.14: the Discord bot answers only in its own Discord server; passwords in
#               launch options hidden from the web panel (and kept when its form is saved); settings keep
#               the decimals typed; Minecraft's server.properties escapes; a switched-off RCON port never
#               blocks a start; one window runs servers; .bat files with Windows line endings; the
#               installer keeps the old program until the new one is in
#        1.1.13: 7 Days to Die: a new world that never finishes loading stops after its
#               tries, a save isn't taken for a stop, and its world is found for backups; the installed
#               program holds every module again (backups had left worlds out); update.bat can't leave a
#               half-updated folder, finds a moved Downloads folder and names the old BaoBun program;
#               ARK mods: replaced creatures stay replaced, plugin mods' spawn codes are read
#        1.1.12: a start file that opens the game and closes (7 Days to Die's
#               startdedicated.bat) is followed instead of restarted; a stop Windows refuses is said, not
#               called stopped; no stuck "updating" after a reboot; Bring here never writes over a world
#               already on this PC; two ARK clusters can each have the same map
#        1.1.11: ARK: put back one player or tribe from a backup, restoring one map leaves the
#               others alone, a save for every map keeps a map's own drops and stacks, mod lists and
#               passwords checked; backups name what they missed and never keep cut-short files; Start
#               and Stop at awkward moments never launch two copies; cloud clean-up can't empty the cloud
#        1.1.10: won't start a second copy of a server already running outside Tofu (the old
#               BaoBun program or a start.bat), update.bat takes the highest version among downloaded zips,
#               ARK Health removes the copies of other games that 1.1.4 and older put in map folders
#        1.1.9: Find existing servers names a server after its own settings or its game (never just
#               the folder), lets you change the name, and reads an earlier Tofu / BaoBun list when it finds one
#        1.1.8: the Discord panel keeps the ARK cluster in a block of its own (a menu of its maps,
#               Start ARK, Stop ARK); 1.1.7's Start ARK / Start Others in the main window were taken out again
#        1.1.6: update.bat - from a downloaded zip to an installed Tofu in one step
#        1.1.5: giving an ARK map its own install folder copies ARK's files only, not the other
#               games that sit in the same folder; the Health page names what isn't ARK's
#        1.1.4: ARK Start all moves on when a map has loaded, RCON on for cluster maps,
#               7 Days to Die's own log in the console, no endless restarts of a server that never comes up
#        1.1.3: buttons always in view, retires the old BaoBun program, ARK mod creatures by map,
#               mod items in drops, CurseForge map search (1.1.2 was built on Dec 1 and never released)
#        1.1.1: home screen cards, 'can friends connect?', server Overview checklist
#        1.1.0: renamed from BaoBun Control Panel to Tofu Server Manager
UPDATE_REPO = "Sideshowev/TofuServerManager"
