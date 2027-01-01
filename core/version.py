"""Tofu's version, and where new versions are published.

VERSION is bumped for each release (build_installer.bat stamps it into the
installer). UPDATE_REPO is the GitHub repository ("owner/name") whose Releases
carry the installers - Tofu checks it once a day and offers the new version.
Leave it empty to turn the check off for builds you don't publish; people can
also point it elsewhere with the "update_repo" setting.
"""

VERSION = "1.1.9"      # 1.1.9: Find existing servers names a server after its own settings or its game (never just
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
