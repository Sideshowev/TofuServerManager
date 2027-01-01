"""Quick settings: the handful of things everyone changes (server name, password,
max players, ...) as a simple form, written to wherever each game keeps them.

Each game has a list of fields. A field says where its value lives:
  ("launch", "-name", "sep")           launch option (-name "X" / -name=X / +x y)
  ("ark_url", "SessionName")           ARK ?Key=Value in the map URL
  ("json", path, "a.b.c")              JSON file, dotted key
  ("ini", path, section, key)          INI (section None = top of file / .properties)
  ("ini_tuple", path, section, key, sub)   Palworld's OptionSettings=(A=1,B="x",...)
  ("xml_prop", path, name)             7 Days to Die <property name=".." value=".."/>
  ("cfg", path, key)                   Arma / DayZ  key = value;  (and srcds  key "value")
  ("dat", path, key)                   Unturned Commands.dat  "Key value" lines
  ("yaml", path, "Block.Key")          Empyrion dedicated.yaml  "    Key: value" under "Block:"
  ("url_q", "KEY")                     ?KEY="value" on the map (Smalland), quoted
  ("exec", "command")                  -exec "cmd value;cmd value" (Hurtworld)
  ("sii", path, key)                   Euro / American Truck server_config.sii  " key: value"
  ("toml", path, "Section.Key")        TOML  key = value  (BeamMP, alt:V); "key" alone = top of file
Paths may contain {data} (Vintage Story data folder), {zomboid}/{pzname}
(Project Zomboid), {unturned} (Unturned server folder), {dst} (DST cluster), {abiotic} (Abiotic
Factor world rules), {corekeeper} (Core Keeper ServerConfig.json),
{config} (the -config file from the launch options), {empyrion} (dedicated.yaml),
{starbound} (storage/starbound_server.config), {tshock} (tshock/config.json),
{exedir} (the folder the server program is in), {truckhome} (Euro / American Truck home folder).
"""

from __future__ import annotations

import json
import os
import re
import shutil
from typing import Dict, List, Optional

from core.mods_common import (_read_lines, _write_lines, documents_dir, get_arg, ini_get, ini_set,
                              lenient_json, rel_or_abs, set_arg, user_home)
from core import safe_write

YESNO = [["true", "Yes"], ["false", "No"]]
SQUAD_CFG = "SquadGame/ServerConfig/Server.cfg"
MORDHAU_INI = "Mordhau/Saved/Config/WindowsServer/Game.ini"
MORDHAU_SECTION = "/Script/Mordhau.MordhauGameSession"
FACTORIO_SETTINGS = "data/server-settings.json"
ASKA_PROPS = "server properties.txt"
AC_INI = "{exedir}/cfg/server_cfg.ini"                       # Assetto Corsa
MTA_CONF = "{exedir}/mods/deathmatch/mtaserver.conf"          # Multi Theft Auto
DDNET_CFG = "{exedir}/data/autoexec_server.cfg"               # DDNet runs it at every start (its data folder)
# Settings files a game reads but never makes itself: Tofu starts them empty.
MADE_BY_TOFU = {DDNET_CFG: "# Server settings - DDNet runs this file every time it starts.\n",
                "{exedir}/server.toml": "# alt:V server settings\n"}
RS2_INI = "ROGame/Config/ROGame.ini"            # RS2 has no PCServer- copy
ACC_CFG = "server/cfg/"
TRUCK_SII = "{truckhome}/server_config.sii"
TRUCK_FIELDS = [
    ("lobby_name", "Server name", "text", ("sii", TRUCK_SII, "lobby_name")),
    ("description", "Description", "text", ("sii", TRUCK_SII, "description")),
    ("welcome_message", "Welcome message", "text", ("sii", TRUCK_SII, "welcome_message")),
    ("password", "Password", "password", ("sii", TRUCK_SII, "password")),
    ("max_players", "Max players", "int", ("sii", TRUCK_SII, "max_players")),
]
CHIV_INI = "UDKGame/Config/PCServer-UDKGame.ini"
RENOWN_INI = "Renown_Combat/Saved/Config/WindowsServer/Game.ini"
RENOWN_SECTION = "/Game/Core/Blueprints/Renown_GameInstance.Renown_GameInstance_C"
NOS_INI = "WRSH/Saved/Config/WindowsServer/Game.ini"
DM_INI = "DeadMatter/Saved/Config/WindowsServer/Game.ini"
NWX_INI = "NWX/Config/ServerSettings.ini"
VON_INI = "BoatGame/Saved/PersistedData/CustomConfig/CustomHostServerUserSettings.ini"
VON_SECTION = "/Script/BoatGame.BGCustomHostServerSettings"
HUMANITZ_INI = "GameServerSettings.ini"
ISLE_INI = "TheIsle/Saved/Config/WindowsServer/Game.ini"
ISLE_SECTION = "/Script/TheIsle.TIGameSession"
ECO_NETWORK = "Configs/Network.eco"
ASTRO_INI = "Astro/Saved/Config/WindowsServer/AstroServerSettings.ini"
ASTRO_SECTION = "/Script/Astro.AstroServerSettings"
RW_PROPS = "server.properties"
FF_INI = "FrozenFlame/Saved/Config/WindowsServer/Game.ini"
CRAFTOPIA_INI = "ServerSetting.ini"
CITADEL_INI = "Citadel/Saved/Config/WindowsServer/Game.ini"
CITADEL_WORLD = ("/Script/Citadel.CitadelGameInstance", "WorldCreationSettings")

GAMES: Dict[str, dict] = {
    "vintage-story": {"note": "Saved to serverconfig.json in the server's data folder.", "fields": [
        ("ServerName", "Server name", "text", ("json", "{data}/serverconfig.json", "ServerName")),
        ("ServerDescription", "Description", "text", ("json", "{data}/serverconfig.json", "ServerDescription")),
        ("WelcomeMessage", "Welcome message", "text", ("json", "{data}/serverconfig.json", "WelcomeMessage")),
        ("Password", "Password (blank = none)", "password", ("json", "{data}/serverconfig.json", "Password")),
        ("MaxClients", "Max players", "int", ("json", "{data}/serverconfig.json", "MaxClients")),
        ("AdvertiseServer", "List on the public server list", "bool", ("json", "{data}/serverconfig.json", "AdvertiseServer")),
    ]},
    "minecraft": {"note": "Saved to server.properties.", "fields": [
        ("motd", "Server message (MOTD)", "text", ("ini", "server.properties", None, "motd")),
        ("max-players", "Max players", "int", ("ini", "server.properties", None, "max-players")),
        ("difficulty", "Difficulty", ["peaceful", "easy", "normal", "hard"], ("ini", "server.properties", None, "difficulty")),
        ("gamemode", "Game mode", ["survival", "creative", "adventure", "spectator"], ("ini", "server.properties", None, "gamemode")),
        ("pvp", "PvP", YESNO, ("ini", "server.properties", None, "pvp")),
        ("white-list", "Whitelist only", YESNO, ("ini", "server.properties", None, "white-list")),
        ("view-distance", "View distance (chunks)", "int", ("ini", "server.properties", None, "view-distance")),
    ]},
    "896660": {"note": "Saved in the launch options. The password must be at least 5 characters and can't "
                       "contain the server name.", "fields": [
        ("name", "Server name", "text", ("launch", "-name", " ")),
        ("world", "World name", "text", ("launch", "-world", " ")),
        ("password", "Password", "password", ("launch", "-password", " ")),
        ("public", "List on the public server list", [["1", "Yes"], ["0", "No"]], ("launch", "-public", " ")),
    ]},
    "2394010": {"note": "Saved to PalWorldSettings.ini (OptionSettings).", "fields": [
        ("ServerName", "Server name", "text", ("ini_tuple", "{palini}", "/Script/Pal.PalGameWorldSettings", "OptionSettings", "ServerName")),
        ("ServerDescription", "Description", "text", ("ini_tuple", "{palini}", "/Script/Pal.PalGameWorldSettings", "OptionSettings", "ServerDescription")),
        ("ServerPassword", "Password", "password", ("ini_tuple", "{palini}", "/Script/Pal.PalGameWorldSettings", "OptionSettings", "ServerPassword")),
        ("AdminPassword", "Admin password", "password", ("ini_tuple", "{palini}", "/Script/Pal.PalGameWorldSettings", "OptionSettings", "AdminPassword")),
        ("ServerPlayerMaxNum", "Max players", "int", ("ini_tuple", "{palini}", "/Script/Pal.PalGameWorldSettings", "OptionSettings", "ServerPlayerMaxNum")),
    ]},
    "2278520": {"note": "Saved to enshrouded_server.json (passwords are set per user group in that file).", "fields": [
        ("name", "Server name", "text", ("json", "enshrouded_server.json", "name")),
        ("slotCount", "Max players", "int", ("json", "enshrouded_server.json", "slotCount")),
    ]},
    "294420": {"note": "Saved to serverconfig.xml (or the file named by -configfile).", "fields": [
        ("ServerName", "Server name", "text", ("xml_prop", "{sdtdcfg}", "ServerName")),
        ("ServerDescription", "Description", "text", ("xml_prop", "{sdtdcfg}", "ServerDescription")),
        ("ServerPassword", "Password", "password", ("xml_prop", "{sdtdcfg}", "ServerPassword")),
        ("ServerMaxPlayerCount", "Max players", "int", ("xml_prop", "{sdtdcfg}", "ServerMaxPlayerCount")),
        ("GameDifficulty", "Difficulty (0 easiest - 5 hardest)", [["0", "0"], ["1", "1"], ["2", "2"], ["3", "3"], ["4", "4"], ["5", "5"]],
         ("xml_prop", "{sdtdcfg}", "GameDifficulty")),
        ("ServerVisibility", "Visibility", [["2", "Public"], ["1", "Friends only"], ["0", "Not listed"]],
         ("xml_prop", "{sdtdcfg}", "ServerVisibility")),
    ],
        # 7 Days to Die 3.0 dropped GameDifficulty from serverconfig.xml (it lives in the in-game
        # Sandbox Options now), so it is only offered for older files that still have it
        "only_if_present": ("GameDifficulty",)},
    "380870": {"note": "Saved to the server's .ini in the Zomboid folder.", "fields": [
        ("PublicName", "Server name", "text", ("ini", "{pzini}", None, "PublicName")),
        ("PublicDescription", "Description", "text", ("ini", "{pzini}", None, "PublicDescription")),
        ("Password", "Password", "password", ("ini", "{pzini}", None, "Password")),
        ("MaxPlayers", "Max players", "int", ("ini", "{pzini}", None, "MaxPlayers")),
        ("Public", "List on the public server list", YESNO, ("ini", "{pzini}", None, "Public")),
        ("PVP", "PvP", YESNO, ("ini", "{pzini}", None, "PVP")),
    ]},
    "258550": {"note": "Saved in the launch options.", "fields": [
        ("hostname", "Server name", "text", ("launch", "+server.hostname", " ")),
        ("description", "Description", "text", ("launch", "+server.description", " ")),
        ("maxplayers", "Max players", "int", ("launch", "+server.maxplayers", " ")),
        ("worldsize", "Map size", "int", ("launch", "+server.worldsize", " ")),
        ("seed", "Map seed", "int", ("launch", "+server.seed", " ")),
    ]},
    "2430930": {"note": "Saved in the launch options, except a name with spaces, which goes to "
                       "GameUserSettings.ini so ARK keeps it whole. Cluster maps use ARK Cluster Settings "
                       "instead.", "fields": [
        ("SessionName", "Server name", "text", ("ark_name", "ShooterGame/Saved/Config/WindowsServer/GameUserSettings.ini")),
        ("ServerPassword", "Password", "password", ("ark_url", "ServerPassword")),
        ("ServerAdminPassword", "Admin password", "password", ("ark_url", "ServerAdminPassword")),
        ("WinLiveMaxPlayers", "Max players", "int", ("launch", "-WinLiveMaxPlayers", "=")),
    ]},
    "376030": {"note": "Saved in the launch options (map URL).", "fields": [
        ("SessionName", "Server name", "text", ("ark_name", "ShooterGame/Saved/Config/WindowsServer/GameUserSettings.ini")),
        ("ServerPassword", "Password", "password", ("ark_url", "ServerPassword")),
        ("ServerAdminPassword", "Admin password", "password", ("ark_url", "ServerAdminPassword")),
        ("MaxPlayers", "Max players", "int", ("ark_url", "MaxPlayers")),
    ]},
    "1829350": {"note": "Saved to ServerHostSettings.json.", "fields": [
        ("Name", "Server name", "text", ("json", "{vrising}", "Name")),
        ("Description", "Description", "text", ("json", "{vrising}", "Description")),
        ("Password", "Password", "password", ("json", "{vrising}", "Password")),
        ("MaxConnectedUsers", "Max players", "int", ("json", "{vrising}", "MaxConnectedUsers")),
        ("ListOnSteam", "List on Steam", "bool", ("json", "{vrising}", "ListOnSteam")),
    ]},
    "233780": {"note": "Saved to the server's .cfg (-config=).", "fields": [
        ("hostname", "Server name", "text", ("cfg", "{config}", "hostname")),
        ("password", "Password", "password", ("cfg", "{config}", "password")),
        ("passwordAdmin", "Admin password", "password", ("cfg", "{config}", "passwordAdmin")),
        ("maxPlayers", "Max players", "int", ("cfg", "{config}", "maxPlayers")),
    ]},
    "223350": {"note": "Saved to serverDZ.cfg (-config=).", "fields": [
        ("hostname", "Server name", "text", ("cfg", "{config}", "hostname")),
        ("password", "Password", "password", ("cfg", "{config}", "password")),
        ("passwordAdmin", "Admin password", "password", ("cfg", "{config}", "passwordAdmin")),
        ("maxPlayers", "Max players", "int", ("cfg", "{config}", "maxPlayers")),
    ]},
    "1874900": {"note": "Saved to the server's config.json (-config).", "fields": [
        ("name", "Server name", "text", ("json", "{config}", "game.name")),
        ("password", "Password", "password", ("json", "{config}", "game.password")),
        ("passwordAdmin", "Admin password", "password", ("json", "{config}", "game.passwordAdmin")),
        ("maxPlayers", "Max players", "int", ("json", "{config}", "game.maxPlayers")),
        ("visible", "List on the server browser", "bool", ("json", "{config}", "game.visible")),
    ]},
    "1110390": {"note": "Saved to Commands.dat.", "fields": [
        ("Name", "Server name", "text", ("dat", "{unturned}/Server/Commands.dat", "Name")),
        ("Password", "Password", "password", ("dat", "{unturned}/Server/Commands.dat", "Password")),
        ("MaxPlayers", "Max players", "int", ("dat", "{unturned}/Server/Commands.dat", "MaxPlayers")),
        ("Map", "Map", "text", ("dat", "{unturned}/Server/Commands.dat", "Map")),
    ]},
    "343050": {"note": "Saved to cluster.ini.", "fields": [
        ("cluster_name", "Server name", "text", ("ini", "{dst}/cluster.ini", "NETWORK", "cluster_name")),
        ("cluster_description", "Description", "text", ("ini", "{dst}/cluster.ini", "NETWORK", "cluster_description")),
        ("cluster_password", "Password", "password", ("ini", "{dst}/cluster.ini", "NETWORK", "cluster_password")),
        ("max_players", "Max players", "int", ("ini", "{dst}/cluster.ini", "GAMEPLAY", "max_players")),
        ("pvp", "PvP", YESNO, ("ini", "{dst}/cluster.ini", "GAMEPLAY", "pvp")),
    ]},
    "443030": {"note": "Saved to Engine.ini / ServerSettings.ini.", "fields": [
        ("ServerName", "Server name", "text", ("ini", "ConanSandbox/Saved/Config/WindowsServer/Engine.ini", "OnlineSubsystem", "ServerName")),
        ("ServerPassword", "Password", "password", ("ini", "ConanSandbox/Saved/Config/WindowsServer/Engine.ini", "OnlineSubsystem", "ServerPassword")),
        ("AdminPassword", "Admin password", "password", ("ini", "ConanSandbox/Saved/Config/WindowsServer/ServerSettings.ini", "ServerSettings", "AdminPassword")),
    ]},
    "4020": {"note": "Saved to garrysmod/cfg/server.cfg and the launch options.", "fields": [
        ("hostname", "Server name", "text", ("cfg", "garrysmod/cfg/server.cfg", "hostname")),
        ("sv_password", "Password", "password", ("cfg", "garrysmod/cfg/server.cfg", "sv_password")),
        ("maxplayers", "Max players", "int", ("launch", "+maxplayers", " ")),
    ]},
    # --- start options / files confirmed by the settings smoke test's gaps (2026-11) ---
    "2857200": {"note": "Saved in the launch options.", "fields": [                       # Abiotic Factor
        ("SteamServerName", "Server name", "text", ("launch", "-SteamServerName", "=")),
        ("ServerPassword", "Password", "password", ("launch", "-ServerPassword", "=")),
        ("MaxServerPlayers", "Max players", "int", ("launch", "-MaxServerPlayers", "=")),
    ]},
    "3017310": {"note": "Saved in the launch options.", "fields": [                       # Soulmask
        ("SteamServerName", "Server name", "text", ("launch", "-SteamServerName", "=")),
        ("PSW", "Password", "password", ("launch", "-PSW", "=")),
        ("adminpsw", "Admin password", "password", ("launch", "-adminpsw", "=")),
        ("MaxPlayers", "Max players", "int", ("launch", "-MaxPlayers", "=")),
    ]},
    "1963720": {"note": "Saved in the launch options. Core Keeper has no server name or password: friends join "
                        "with the Game ID, which the server writes to GameID.txt next to its program.", "fields": [                                           # Core Keeper
        ("worldname", "World name", "text", ("launch", "-worldname", " ")),
        ("maxplayers", "Max players", "int", ("launch", "-maxplayers", " ")),
    ]},
    "581330": {"note": "Saved in the launch options.", "fields": [                        # Insurgency: Sandstorm
        ("hostname", "Server name", "text", ("launch", "-hostname", "=")),
    ]},
    "3792580": {"note": "Saved to ServerSettings.ini (the game writes it on its first start).", "fields": [  # SCUM
        ("scum.ServerName", "Server name", "text", ("ini", "SCUM/Saved/Config/WindowsServer/ServerSettings.ini", "General", "scum.ServerName")),
        ("scum.ServerPassword", "Password", "password", ("ini", "SCUM/Saved/Config/WindowsServer/ServerSettings.ini", "General", "scum.ServerPassword")),
        ("scum.MaxPlayers", "Max players", "int", ("ini", "SCUM/Saved/Config/WindowsServer/ServerSettings.ini", "General", "scum.MaxPlayers")),
    ]},
    "3349480": {"note": "Saved to MoriaServerConfig.ini (the game writes it on its first start).", "fields": [
        ("Name", "World name", "text", ("ini", "MoriaServerConfig.ini", "World", "Name")),
        ("OptionalPassword", "Password", "password", ("ini", "MoriaServerConfig.ini", "Main", "OptionalPassword")),
    ]},
    "2465200": {"note": "Saved to dedicatedserver.cfg in the server's data folder (Tofu makes it if it isn't "
                        "there). Up to 8 players.", "fields": [
        ("ServerName", "Server name", "text", ("json", "{sotf}", "ServerName")),
        ("Password", "Password", "password", ("json", "{sotf}", "Password")),
        ("MaxPlayers", "Max players", "int", ("json", "{sotf}", "MaxPlayers")),
    ]},
    "232130": {"note": "Name and passwords are saved to PCServer-KFGame.ini, max players in the launch options "
                       "(the game ignores the file for that). Survival allows up to 6.", "fields": [   # Killing Floor 2
        ("ServerName", "Server name", "text", ("ini", "KFGame/Config/PCServer-KFGame.ini", "Engine.GameReplicationInfo", "ServerName")),
        ("GamePassword", "Password", "password", ("ini", "KFGame/Config/PCServer-KFGame.ini", "Engine.AccessControl", "GamePassword")),
        ("AdminPassword", "Admin password", "password", ("ini", "KFGame/Config/PCServer-KFGame.ini", "Engine.AccessControl", "AdminPassword")),
        ("MaxPlayers", "Max players", "int", ("ark_url", "MaxPlayers")),
    ]},
    "1690800": {"note": "Satisfactory has no setting for its server name or passwords: start the server, then in "
                        "the game open Server Manager, add this server and claim it - the game asks for a name "
                        "and an admin password there. Max players is saved to Game.ini.", "fields": [
        ("MaxPlayers", "Max players", "int", ("ini", "FactoryGame/Saved/Config/WindowsServer/Game.ini", "/Script/Engine.GameSession", "MaxPlayers")),
    ]},
    "2131400": {"note": "Saved to Game.ini. VEIN has no admin password - admins are listed by Steam ID in the "
                        "same file.", "fields": [                                              # VEIN
        ("ServerName", "Server name", "text", ("ini", "Vein/Saved/Config/WindowsServer/Game.ini", "/Script/Vein.VeinGameSession", "ServerName")),
        ("Password", "Password", "password", ("ini", "Vein/Saved/Config/WindowsServer/Game.ini", "/Script/Vein.VeinGameSession", "Password")),
        ("MaxPlayers", "Max players", "int", ("ini", "Vein/Saved/Config/WindowsServer/Game.ini", "/Script/Engine.GameSession", "MaxPlayers")),
    ]},
    "1026340": {"note": "Saved to serversettings.xml (the game writes it on its first start). Up to 16 players.",
                "fields": [                                                                    # Barotrauma
        ("name", "Server name", "text", ("xml_attr", "serversettings.xml", "name")),   # ServerName is only a copy
        ("password", "Password", "password", ("xml_attr", "serversettings.xml", "password")),
        ("MaxPlayers", "Max players", "int", ("xml_attr", "serversettings.xml", "MaxPlayers")),
    ]},
    "298740": {"note": "Saved to SpaceEngineers-Dedicated.cfg. A join password can only be set with the game's "
                       "own setup tool (it is stored scrambled).", "fields": [                   # Space Engineers
        ("ServerName", "Server name", "text", ("xml_el", "{secfg}", "ServerName")),
        ("WorldName", "World name", "text", ("xml_el", "{secfg}", "WorldName")),
        ("MaxPlayers", "Max players", "int", ("xml_el", "{secfg}", "MaxPlayers")),
    ]},
    "600760": {"note": "Saved in the launch options: Stationeers writes its setting.xml again from them on every "
                       "start, so a change made in the file would be lost.", "fields": [       # Stationeers
        ("ServerName", "Server name", "text", ("settings_arg", "ServerName")),
        ("ServerPassword", "Password", "password", ("settings_arg", "ServerPassword")),
        ("ServerMaxPlayers", "Max players", "int", ("settings_arg", "ServerMaxPlayers")),
    ]},
    # any Source engine server (srcds: CS:S, TF2, L4D2, HL2DM, mods ...) and CS2
    "source": {"note": "Saved to the game's cfg/server.cfg (Tofu makes the file if the game didn't ship one) "
                       "and the launch options.", "fields": [
        ("hostname", "Server name", "text", ("cfg", "{srccfg}", "hostname")),
        ("sv_password", "Password", "password", ("cfg", "{srccfg}", "sv_password")),
        ("rcon_password", "Admin (RCON) password", "password", ("cfg", "{srccfg}", "rcon_password")),
        ("maxplayers", "Max players", "int", ("launch", "{maxplayers}", " ")),
        # without a game server login token Valve keeps the server off the public list (Counter-Strike 2
        # and other Source games); made at steamcommunity.com/dev/managegameservers with the game's app id
        ("sv_setsteamaccount", "Steam game server token (for the public list)", "password",
         ("launch", "+sv_setsteamaccount", " ")),
    ]},
    # Terraria (Steam app and the official zip): the dedicated server's own launch options
    "105600": {"note": "Saved in the launch options.", "fields": [
        ("players", "Max players", "int", ("launch", "-players", " ")),
        ("password", "Password (blank = none)", "password", ("launch", "-password", " ")),
        ("motd", "Message of the day", "text", ("launch", "-motd", " ")),
    ]},
    "bedrock": {"note": "Saved to server.properties.", "fields": [
        ("server-name", "Server name", "text", ("ini", "server.properties", None, "server-name")),
        ("max-players", "Max players", "int", ("ini", "server.properties", None, "max-players")),
        ("gamemode", "Game mode", ["survival", "creative", "adventure"], ("ini", "server.properties", None, "gamemode")),
        ("difficulty", "Difficulty", ["peaceful", "easy", "normal", "hard"], ("ini", "server.properties", None, "difficulty")),
        ("allow-cheats", "Allow cheats", YESNO, ("ini", "server.properties", None, "allow-cheats")),
        ("allow-list", "Allow list only", YESNO, ("ini", "server.properties", None, "allow-list")),
    ]},
    # Icarus keeps its other settings in the Windows user's AppData (shared by every Icarus
    # server on the PC), so only the launch option that names the server is offered here.
    # Round 134: games that had no settings page. Files and keys from each game's own server guide.
    "33905": {"note": "Saved to server.cfg (-config=).", "fields": [                    # ARMA 2
        ("hostname", "Server name", "text", ("cfg", "{config}", "hostname")),
        ("password", "Password", "password", ("cfg", "{config}", "password")),
        ("passwordAdmin", "Admin password", "password", ("cfg", "{config}", "passwordAdmin")),
        ("maxPlayers", "Max players", "int", ("cfg", "{config}", "maxPlayers")),
    ]},
    "215350": {"note": "Saved to System/KillingFloor.ini; max players goes on the map line.", "fields": [  # Killing Floor
        ("ServerName", "Server name", "text", ("ini", "System/KillingFloor.ini", "Engine.GameReplicationInfo", "ServerName")),
        ("GamePassword", "Password", "password", ("ini", "System/KillingFloor.ini", "Engine.AccessControl", "GamePassword")),
        ("AdminPassword", "Admin password", "password", ("ini", "System/KillingFloor.ini", "Engine.AccessControl", "AdminPassword")),
        ("MaxPlayers", "Max players", "int", ("ark_url", "MaxPlayers")),
    ]},
    "418480": {"note": "Saved to ROGame/Config/ROGame.ini (made on the first start); max players goes "
                       "on the map line.", "fields": [                                    # Rising Storm 2
        ("ServerName", "Server name", "text", ("ini", RS2_INI, "Engine.GameReplicationInfo", "ServerName")),
        ("GamePassword", "Password", "password", ("ini", RS2_INI, "Engine.AccessControl", "GamePassword")),
        ("AdminPassword", "Admin password", "password", ("ini", RS2_INI, "Engine.AccessControl", "AdminPassword")),
        ("MaxPlayers", "Max players", "int", ("ark_url", "MaxPlayers")),
    ]},
    "220070": {"note": "Saved to UDKGame/Config/PCServer-UDKGame.ini (made on the first start).", "fields": [                                    # Chivalry
        ("ServerName", "Server name", "text", ("ini", CHIV_INI, "Engine.GameReplicationInfo", "ServerName")),
        ("GamePassword", "Password", "password", ("ini", CHIV_INI, "Engine.AccessControl", "GamePassword")),
        ("AdminPassword", "Admin password", "password", ("ini", CHIV_INI, "Engine.AccessControl", "AdminPassword")),
        ("MaxPlayers", "Max players", "int", ("ini", CHIV_INI, "Engine.GameInfo", "MaxPlayers")),
    ]},
    "1512690": {"note": "Saved to Renown_Combat/Saved/Config/WindowsServer/Game.ini.", "fields": [   # Renown
        ("ServerName", "Server name", "text", ("ini", RENOWN_INI, RENOWN_SECTION, "ServerName")),
        ("ServerPassword", "Password", "password", ("ini", RENOWN_INI, RENOWN_SECTION, "ServerPassword")),
        ("AdminPassword", "Admin password", "password", ("ini", RENOWN_INI, RENOWN_SECTION, "AdminPassword")),
        ("MaxPlayers", "Max players", "int", ("ini", RENOWN_INI, RENOWN_SECTION, "MaxPlayers")),
    ]},
    "2329680": {"note": "Saved to WRSH/Saved/Config/WindowsServer/Game.ini. A password only counts with "
                        "\"Password needed\" on.", "fields": [                               # No One Survived
        ("ServerName", "Server name", "text", ("ini", NOS_INI, "ServerSetting", "ServerName")),
        ("NeedPassword", "Password needed", [["True", "Yes"], ["False", "No"]], ("ini", NOS_INI, "ServerSetting", "NeedPassword")),
        ("Password", "Password", "password", ("ini", NOS_INI, "ServerSetting", "Password")),
        ("AdminPassword", "Admin password", "password", ("ini", NOS_INI, "ServerSetting", "AdminPassword")),
        ("MaxPlayers", "Max players", "int", ("ini", NOS_INI, "ServerSetting", "MaxPlayers")),
    ]},
    "2584780": {"note": "Saved to DeadMatter/Saved/Config/WindowsServer/Game.ini.", "fields": [   # Dead Matter
        ("ServerName", "Server name", "text", ("ini", DM_INI, "/script/deadmatter.survivalbasegamestate", "ServerName")),
        ("Password", "Password", "password", ("ini", DM_INI, "/script/deadmatter.survivalbasegamestate", "Password")),
        ("MaxPlayers", "Max players", "int", ("ini", DM_INI, "/script/engine.gamesession", "MaxPlayers")),
    ]},
    "3796810": {"note": "Saved to NWX/Config/ServerSettings.ini (Tofu makes it from the game's example).", "fields": [  # Nightingale
        ("Password", "Password", "password", ("ini", NWX_INI, "/Script/NWX.NWXServerSettings", "Password")),
        ("AdminPassword", "Admin password", "password", ("ini", NWX_INI, "/Script/NWX.NWXServerSettings", "AdminPassword")),
    ]},
    "3937860": {"note": "Saved to the game's CustomHostServerUserSettings.ini (made on the first start). Players "
                        "join with the code in DedicatedServerMagicJoinCode.txt.", "fields": [   # Voyagers of Nera
        ("HostServerDisplayName", "Server name", "text", ("ini", VON_INI, VON_SECTION, "HostServerDisplayName")),
        ("HostServerPassword", "Password", "password", ("ini", VON_INI, VON_SECTION, "HostServerPassword")),
        ("MaxPlayers", "Max players", "int", ("ini", VON_INI, VON_SECTION, "MaxPlayers")),
    ]},
    "3930080": {"note": "Saved to DedicatedServerConfig.json (the game makes it on its first start).", "fields": [  # Nuclear Option
        ("ServerName", "Server name", "text", ("json", "DedicatedServerConfig.json", "ServerName")),
        ("Password", "Password", "password", ("json", "DedicatedServerConfig.json", "Password")),
        ("MaxPlayers", "Max players", "int", ("json", "DedicatedServerConfig.json", "MaxPlayers")),
    ]},
    "2533070": {"note": "Saved to dedicated_server_config.json. Up to 6 players.", "fields": [   # TerraTech Worlds
        ("Password", "Password", "password", ("json", "dedicated_server_config.json", "Password")),
        ("SlotCount", "Max players (1-6)", "int", ("json", "dedicated_server_config.json", "SlotCount")),
    ]},
    "1489630": {"note": "Saved to server_config.xml next to the server program. Up to 16 players.", "fields": [  # Carrier Command 2
        ("server_name", "Server name", "text", ("xml_attr", "server_config.xml", "server_name")),
        ("password", "Password", "password", ("xml_attr", "server_config.xml", "password")),
        ("max_players", "Max players", "int", ("xml_attr", "server_config.xml", "max_players")),
    ]},
    "2227360": {"note": "Saved to configs/server.json (Tofu makes it from configs/default.json and names it "
                        "with -config).", "fields": [  # Plains of Pain
        ("serverName", "Server name", "text", ("json", "configs/server.json", "serverName")),
        ("password", "Password", "password", ("json", "configs/server.json", "password")),
        ("maxPlayers", "Max players", "int", ("json", "configs/server.json", "maxPlayers")),
    ]},
    "374040": {"note": "Saved to dedicated_server/server_config.json.", "fields": [       # Portal Knights
        ("name", "Server name", "text", ("json", "dedicated_server/server_config.json", "basicServerData.name")),
    ]},
    "2662210": {"note": "Saved in the launch options.", "fields": [                     # Astro Colony
        ("SteamServerName", "Server name", "text", ("launch", "-SteamServerName", "=")),
    ]},
    # Round 135
    "2239530": {"note": "Saved to server_config.sii in the server's home folder (Documents\\American Truck "
                        "Simulator, or -homedir). Up to 8 players.", "fields": TRUCK_FIELDS},   # American Truck
    "1948160": {"note": "Saved to server_config.sii in the server's home folder (Documents\\Euro Truck "
                        "Simulator 2, or -homedir). Up to 8 players.", "fields": TRUCK_FIELDS},  # Euro Truck 2
    "1430110": {"note": "Saved to server/cfg/settings.json and configuration.json (the game makes them on its "
                        "first start).", "fields": [                                   # Assetto Corsa Competizione
        ("serverName", "Server name", "text", ("json", ACC_CFG + "settings.json", "serverName")),
        ("password", "Password", "password", ("json", ACC_CFG + "settings.json", "password")),
        ("adminPassword", "Admin password", "password", ("json", ACC_CFG + "settings.json", "adminPassword")),
        ("maxCarSlots", "Max cars", "int", ("json", ACC_CFG + "settings.json", "maxCarSlots")),
        ("registerToLobby", "List in the public lobby", [["1", "Yes"], ["0", "No"]],
         ("json", ACC_CFG + "configuration.json", "registerToLobby")),
    ]},
    "565060": {"note": "Saved in the launch options. The join password lives in the galaxy's server.ini.",
               "fields": [                                                             # Avorion
        ("server-name", "Server name", "text", ("launch", "--server-name", " ")),
        ("max-players", "Max players", "int", ("launch", "--max-players", " ")),
        ("galaxy-name", "Galaxy (world) name", "text", ("launch", "--galaxy-name", " ")),
    ]},
    "4940": {"note": "Saved in the launch options.", "fields": [                       # Natural Selection 2
        ("name", "Server name", "text", ("launch", "-name", " ")),
        ("password", "Password", "password", ("launch", "-password", " ")),
        ("limit", "Max players", "int", ("launch", "-limit", " ")),
        ("map", "Map", "text", ("launch", "-map", " ")),
    ]},
    "920720": {"note": "Saved in the launch options. The Customer and Provider keys from your realm page "
                       "go there too.", "fields": [                                     # Last Oasis
        ("identifier", "Server name (identifier)", "text", ("launch", "-identifier", "=")),
        ("slots", "Max players", "int", ("launch", "-slots", "=")),
    ]},
    "2089300": {"note": "Saved in the launch options. Password and max players live in ServerSettings.ini "
                        "(Settings tab).", "fields": [
        ("SteamServerName", "Server name", "text", ("launch", "-SteamServerName", "=")),
    ]},
    # Squad: Key=Value lines, text in quotes. A FIXEDMAXPLAYERS= launch option wins over
    # MaxPlayers, so Max players changes both.
    "403240": {"note": "Saved to SquadGame/ServerConfig/Server.cfg.", "fields": [
        ("ServerName", "Server name", "text", ("kv", SQUAD_CFG, "ServerName", True)),
        ("MaxPlayers", "Max players", "int", ("kv", SQUAD_CFG, "MaxPlayers", False)),
        ("ShouldAdvertise", "Show in the server browser", YESNO, ("kv", SQUAD_CFG, "ShouldAdvertise", False)),
        ("PublicQueueLimit", "Queue size (0 = no queue)", "int", ("kv", SQUAD_CFG, "PublicQueueLimit", False)),
    ]},
    "629800": {"note": "Saved to Mordhau/Saved/Config/WindowsServer/Game.ini.", "fields": [
        ("ServerName", "Server name", "text", ("ini", MORDHAU_INI, MORDHAU_SECTION, "ServerName")),
        ("ServerPassword", "Password (blank = none)", "password",
         ("ini", MORDHAU_INI, MORDHAU_SECTION, "ServerPassword")),
        ("AdminPassword", "Admin password", "password", ("ini", MORDHAU_INI, MORDHAU_SECTION, "AdminPassword")),
        ("MaxSlots", "Max players", "int", ("ini", MORDHAU_INI, MORDHAU_SECTION, "MaxSlots")),
    ]},
    # ASKA: "server properties.txt" next to the server, "key = value" lines. It can't start
    # without a Steam game server token (made for the game's app id, 1898300).
    "3246670": {"note": "Saved to \"server properties.txt\". ASKA needs a Steam game server token: make one at "
                        "steamcommunity.com/dev/managegameservers with app ID 1898300 and paste it here.",
                "fields": [
        ("server name", "Server name", "text", ("kv", ASKA_PROPS, "server name", False, " = ")),
        ("password", "Password (blank = none)", "password", ("kv", ASKA_PROPS, "password", False, " = ")),
        ("authentication token", "Steam game server token", "password",
         ("kv", ASKA_PROPS, "authentication token", False, " = ")),
    ]},
    # The Isle (Evrima): the password only counts while bServerPassword is true, so Tofu sets both.
    "412680": {"note": "Saved to TheIsle/Saved/Config/WindowsServer/Game.ini.", "fields": [
        ("ServerName", "Server name", "text", ("ini", ISLE_INI, ISLE_SECTION, "ServerName")),
        ("ServerPassword", "Password (blank = none)", "password", ("ini", ISLE_INI, ISLE_SECTION, "ServerPassword")),
        ("MaxPlayerCount", "Max players", "int", ("ini", ISLE_INI, ISLE_SECTION, "MaxPlayerCount")),
    ]},
    # FiveM (FXServer zip): server.cfg lines are "name value", text in quotes.
    # Round 136: files next to the server program ({exedir})
    "302550": {"note": "Saved to cfg/server_cfg.ini next to acServer.exe.", "fields": [      # Assetto Corsa
        ("NAME", "Server name", "text", ("ini", AC_INI, "SERVER", "NAME")),
        ("PASSWORD", "Password", "password", ("ini", AC_INI, "SERVER", "PASSWORD")),
        ("ADMIN_PASSWORD", "Admin password", "password", ("ini", AC_INI, "SERVER", "ADMIN_PASSWORD")),
        ("MAX_CLIENTS", "Max players (no more than the track's pit boxes)", "int",
         ("ini", AC_INI, "SERVER", "MAX_CLIENTS")),
        ("REGISTER_TO_LOBBY", "List in the public lobby", [["1", "Yes"], ["0", "No"]],
         ("ini", AC_INI, "SERVER", "REGISTER_TO_LOBBY")),
    ]},
    "mta": {"note": "Saved to mods/deathmatch/mtaserver.conf next to MTA Server.exe.", "fields": [
        ("servername", "Server name", "text", ("xml_el", MTA_CONF, "servername")),
        ("password", "Password", "password", ("xml_el", MTA_CONF, "password")),
        ("maxplayers", "Max players", "int", ("xml_el", MTA_CONF, "maxplayers")),
    ]},
    "openmp": {"note": "Saved to config.json next to omp-server.exe.", "fields": [
        ("name", "Server name", "text", ("json", "{exedir}/config.json", "name")),
        ("password", "Password", "password", ("json", "{exedir}/config.json", "password")),
        ("max_players", "Max players", "int", ("json", "{exedir}/config.json", "max_players")),
    ]},
    "ragemp": {"note": "Saved to conf.json next to ragemp-server.exe.", "fields": [
        ("name", "Server name", "text", ("json", "{exedir}/conf.json", "name")),
        ("maxplayers", "Max players", "int", ("json", "{exedir}/conf.json", "maxplayers")),
        ("announce", "List in the public server list", YESNO, ("json", "{exedir}/conf.json", "announce")),
    ]},
    "beammp": {"note": "Saved to ServerConfig.toml next to BeamMP-Server.exe. The auth key comes from "
                       "keymaster.beammp.com.", "fields": [
        ("Name", "Server name", "text", ("toml", "{exedir}/ServerConfig.toml", "General.Name")),
        ("MaxPlayers", "Max players", "int", ("toml", "{exedir}/ServerConfig.toml", "General.MaxPlayers")),
        ("Private", "Hidden from the public list", YESNO, ("toml", "{exedir}/ServerConfig.toml", "General.Private")),
        ("AuthKey", "BeamMP auth key", "password", ("toml", "{exedir}/ServerConfig.toml", "General.AuthKey")),
    ]},
    "altv": {"note": "Saved to server.toml next to altv-server.exe.", "fields": [
        ("name", "Server name", "text", ("toml", "{exedir}/server.toml", "name")),
        ("password", "Password", "password", ("toml", "{exedir}/server.toml", "password")),
        ("players", "Max players", "int", ("toml", "{exedir}/server.toml", "players")),
        ("announce", "List in the public server list", YESNO, ("toml", "{exedir}/server.toml", "announce")),
    ]},
    "ddnet": {"note": "Saved to data/autoexec_server.cfg, which the server runs at start. A copy in your "
                      "AppData\\Roaming\\DDNet folder would win over it.",
              "fields": [
        ("sv_name", "Server name", "text", ("convar", DDNET_CFG, "sv_name")),
        ("password", "Password", "password", ("convar", DDNET_CFG, "password")),
        ("sv_max_clients", "Max players", "int", ("convar", DDNET_CFG, "sv_max_clients")),
    ]},
    "fivem": {"note": "Saved to server.cfg (the one named by +exec). The license key comes from "
                      "keymaster.fivem.net.", "fields": [
        ("sv_hostname", "Server name", "text", ("convar", "{fivemcfg}", "sv_hostname")),
        ("sv_maxclients", "Max players", "int", ("convar", "{fivemcfg}", "sv_maxclients")),
        ("sv_licenseKey", "Cfx.re license key", "password", ("convar", "{fivemcfg}", "sv_licenseKey")),
    ]},
    # Path of Titans (installed with AlderonGamesCmd): it won't start without a hosting token.
    "pathoftitans": {"note": "Saved in the launch options. Get the hosting token at "
                             "alderongames.com/oauth/hosting-token (you must own the game).", "fields": [
        ("AuthToken", "Hosting token", "password", ("launch", "-AuthToken", "=")),
    ]},
    # HumanitZ: GameServerSettings.ini next to the server; text in quotes. Before the first
    # start Tofu copies the REF_ file the game ships, which lists every setting.
    "2728330": {"note": "Saved to GameServerSettings.ini ([Host Settings]).", "fields": [
        ("ServerName", "Server name", "text", ("ini", HUMANITZ_INI, "Host Settings", "ServerName", True)),
        ("Password", "Password (blank = none)", "password", ("ini", HUMANITZ_INI, "Host Settings", "Password", True)),
        ("AdminPass", "Admin password", "password", ("ini", HUMANITZ_INI, "Host Settings", "AdminPass", True)),
        ("MaxPlayers", "Max players", "int", ("ini", HUMANITZ_INI, "Host Settings", "MaxPlayers")),
    ]},
    # --- round 31: survival games whose settings places were checked against each game's docs
    # and the Pterodactyl egg (2026-12). Not in first_settings.TRUSTED until a smoke run. ---
    "556450": {"note": "Saved in the launch options (they win over the game's config file).", "fields": [  # The Forest
        ("servername", "Server name", "text", ("launch", "-servername", " ")),
        ("serverpassword", "Password (blank = none)", "password", ("launch", "-serverpassword", " ")),
        ("serverpasswordadmin", "Admin password", "password", ("launch", "-serverpasswordadmin", " ")),
        ("serverplayers", "Max players", "int", ("launch", "-serverplayers", " ")),
    ]},
    "530870": {"note": "Saved to dedicated.yaml (ServerConfig). Admins are listed by Steam ID in "
                       "Saves/adminconfig.yaml.", "fields": [                                   # Empyrion
        ("Srv_Name", "Server name", "text", ("yaml", "{empyrion}", "ServerConfig.Srv_Name")),
        ("Srv_Password", "Password (blank = none)", "password", ("yaml", "{empyrion}", "ServerConfig.Srv_Password")),
        ("Srv_MaxPlayers", "Max players", "int", ("yaml", "{empyrion}", "ServerConfig.Srv_MaxPlayers")),
    ]},
    "739590": {"note": "Saved to Configs/Network.eco. Admins are listed in Configs/Users.eco.", "fields": [  # Eco
        ("Name", "Server name", "text", ("json", ECO_NETWORK, "Name")),
        ("Password", "Password (blank = none)", "password", ("json", ECO_NETWORK, "Password")),
        ("DefaultSlots", "Max players (-1 = no limit)", "int", ("json", ECO_NETWORK, "DefaultSlots")),
    ]},
    "tshock": {"note": "Saved to tshock/config.json (TShock writes it on its first start). Admins: TShock "
                       "writes a one-time code to tshock/setup-code.txt; type /setup <code> in the game.",
               "fields": [                                                                  # TShock
        ("ServerName", "Server name", "text", ("json", "{tshock}", "Settings.ServerName")),
        ("ServerPassword", "Password (blank = none)", "password", ("json", "{tshock}", "Settings.ServerPassword")),
        ("MaxSlots", "Max players", "int", ("json", "{tshock}", "Settings.MaxSlots")),
    ]},
    "728470": {"note": "Saved to AstroServerSettings.ini (the game writes it on its first start). The owner "
                       "is the Steam name that gets admin rights.", "fields": [               # ASTRONEER
        ("ServerName", "Server name", "text", ("ini", ASTRO_INI, ASTRO_SECTION, "ServerName")),
        ("ServerPassword", "Password (blank = none)", "password", ("ini", ASTRO_INI, ASTRO_SECTION, "ServerPassword")),
        ("OwnerName", "Owner's Steam name", "text", ("ini", ASTRO_INI, ASTRO_SECTION, "OwnerName")),
    ]},
    "211820": {"note": "Saved to storage/starbound_server.config. Starbound has no single join password: "
                       "add accounts under serverUsers and turn off allowAnonymousConnections in that file.",
               "fields": [                                                                  # Starbound
        ("serverName", "Server name", "text", ("json", "{starbound}", "serverName")),
        ("maxPlayers", "Max players", "int", ("json", "{starbound}", "maxPlayers")),
    ]},
    "2667530": {"note": "Saved in the launch options. The server shows the world's name (pick the world with "
                        "-worldGuid); the password is up to 8 letters and numbers, 3 to 15 players.",
                "fields": [                                                                 # Sunkenland
        ("password", "Password (blank = none)", "password", ("launch", "-password", " ")),
        ("maxPlayerCapacity", "Max players", "int", ("launch", "-maxPlayerCapacity", " ")),
    ]},
    "339010": {"note": "Saved to server.properties (Tofu makes it from server.example.properties).",
               "fields": [                                                                  # Rising World
        ("Server_Name", "Server name", "text", ("ini", RW_PROPS, None, "Server_Name")),
        ("Server_Password", "Password (blank = none)", "password", ("ini", RW_PROPS, None, "Server_Password")),
        ("Settings_MaxPlayers", "Max players", "int", ("ini", RW_PROPS, None, "Settings_MaxPlayers")),
    ]},
    "1348640": {"note": "Name and admin (RCON) password are saved in the launch options; password and max "
                        "players in Game.ini.", "fields": [                                  # Frozen Flame
        ("MetaGameServerName", "Server name", "text", ("launch", "-MetaGameServerName", "=")),
        ("ServerPassword", "Password (blank = none)", "password",
         ("ini", FF_INI, "/Script/FrozenFlame.FGameSession", "ServerPassword", True)),
        ("RconPassword", "Admin (RCON) password", "password", ("launch", "-RconPassword", "=")),
        ("MaxPlayers", "Max players", "int", ("ini", FF_INI, "/Script/Engine.GameSession", "MaxPlayers")),
    ]},
    "1420710": {"note": "Saved to ServerSettings.ini (the game writes it on its first start).",
                "fields": [                                                                 # Night of the Dead
        ("ServerName", "Server name", "text", ("ini", "{notd}", "ServerSettings", "ServerName")),
        ("Password", "Password (blank = none)", "password", ("ini", "{notd}", "ServerSettings", "Password")),
        ("IngameAdminPassword", "Admin password", "password",
         ("ini", "{notd}", "SystemSettings", "IngameAdminPassword")),
        ("MaxPlayers", "Max players", "int", ("ini", "{notd}", "ServerSettings", "MaxPlayers")),
    ]},
    "808040": {"note": "Saved in the launch options (on the map). A password needs at least 3 characters.",
               "fields": [                                                                  # Smalland
        ("SERVERNAME", "Server name", "text", ("url_q", "SERVERNAME")),
        ("WORLDNAME", "World name", "text", ("url_q", "WORLDNAME")),
        ("PASSWORD", "Password (blank = none)", "password", ("url_q", "PASSWORD")),
    ]},
    "405100": {"note": "Saved in the launch options (-exec). Hurtworld has no join password; admins are "
                       "added by Steam ID with addadmin.", "fields": [                       # Hurtworld
        ("servername", "Server name", "text", ("exec", "servername")),
        ("maxplayers", "Max players", "int", ("exec", "maxplayers")),
    ]},
    "824360": {"note": "Saved in the launch options (map URL); a server name with spaces goes to "
                       "GameUserSettings.ini.", "fields": [                                   # PixARK
        ("SessionName", "Server name", "text", ("ark_name", "ShooterGame/Saved/Config/WindowsServer/GameUserSettings.ini")),
        ("ServerPassword", "Password", "password", ("ark_url", "ServerPassword")),
        ("ServerAdminPassword", "Admin password", "password", ("ark_url", "ServerAdminPassword")),
        ("MaxPlayers", "Max players", "int", ("ark_url", "MaxPlayers")),
    ]},
    "2915550": {"note": "Saved to app.cfg next to the server program (Tofu makes it if it isn't there).",
                "fields": [                                                                 # Foundry
        ("server_name", "Server name", "text", ("kv", "app.cfg", "server_name", False)),
        ("server_world_name", "World name", "text", ("kv", "app.cfg", "server_world_name", False)),
        ("server_password", "Password (blank = none)", "password", ("kv", "app.cfg", "server_password", False)),
        ("server_max_players", "Max players", "int", ("kv", "app.cfg", "server_max_players", False)),
    ]},
    "1670340": {"note": "Saved to ServerSetting.ini (the game writes it on its first start). The password is "
                        "an 8-digit number.", "fields": [                                     # Craftopia
        ("name", "World name", "text", ("ini", CRAFTOPIA_INI, "GameWorld", "name")),
        ("serverPassword", "Password (8 digits, blank = none)", "password",
         ("ini", CRAFTOPIA_INI, "Host", "serverPassword")),
        ("maxPlayerNumber", "Max players", "int", ("ini", CRAFTOPIA_INI, "Host", "maxPlayerNumber")),
    ]},
    "748090": {"note": "Saved in the launch options. Admins are set per world in permissionusers.json.",
               "fields": [                                                                  # Colony Survival
        ("server.name", "Server name", "text", ("launch", "+server.name", " ")),
        ("server.world", "World name", "text", ("launch", "+server.world", " ")),
        ("server.password", "Password (blank = none)", "password", ("launch", "+server.password", " ")),
        ("server.maxplayers", "Max players", "int", ("launch", "+server.maxplayers", " ")),
    ]},
    "367970": {"note": "Saved to MedievalEngineers-Dedicated.cfg. Medieval Engineers has no join password: "
                       "keep a server private with a Steam group (GroupID).", "fields": [    # Medieval Engineers
        ("ServerName", "Server name", "text", ("xml_el", "{mecfg}", "ServerName")),
        ("WorldName", "World name", "text", ("xml_el", "{mecfg}", "WorldName")),
        ("MaxPlayers", "Max players", "int", ("xml_el", "{mecfg}", "MaxPlayers")),
    ]},
    "489650": {"note": "Saved to Game.ini (the game writes it on its first start).", "fields": [  # Citadel
        ("ServerName", "Server name", "text", ("ini_tuple", CITADEL_INI) + CITADEL_WORLD + ("ServerName",)),
        ("Password", "Password (blank = none)", "password", ("ini_tuple", CITADEL_INI) + CITADEL_WORLD + ("Password",)),
        ("AdminPassword", "Admin password", "password", ("ini", CITADEL_INI, "/Script/Citadel.SocialManager", "Password")),
        ("PlayerLimit", "Max players", "int", ("ini_tuple", CITADEL_INI) + CITADEL_WORLD + ("PlayerLimit",)),
    ]},
    "1169370": {"note": "Saved in the launch options. Necesse has no server name; the owner gets admin "
                        "rights when they join with that name.", "fields": [                 # Necesse
        ("password", "Password (blank = none)", "password", ("launch", "-password", " ")),
        ("slots", "Max players", "int", ("launch", "-slots", " ")),
        ("owner", "Owner's player name", "text", ("launch", "-owner", " ")),
    ]},
    "1794810": {"note": "Saved in the launch options. Admins are listed by Steam ID in -ServerAdminAccounts.",
                "fields": [                                                                 # Myth of Empires
        ("SessionName", "Server name", "text", ("launch", "-SessionName", "=")),
        ("MaxPlayers", "Max players", "int", ("launch", "-MaxPlayers", "=")),
    ]},
    # Factorio (the official zip): data/server-settings.json, which Tofu makes from the
    # example file the game ships and names in the launch options.
    "factorio": {"note": "Saved to data/server-settings.json. To show in the public server list, Factorio "
                         "also needs your factorio.com user name and token.", "fields": [
        ("name", "Server name", "text", ("json", FACTORIO_SETTINGS, "name")),
        ("description", "Description", "text", ("json", FACTORIO_SETTINGS, "description")),
        ("game_password", "Password (blank = none)", "password", ("json", FACTORIO_SETTINGS, "game_password")),
        ("max_players", "Max players (0 = no limit)", "int", ("json", FACTORIO_SETTINGS, "max_players")),
        ("public", "Show in the public server list", YESNO, ("json", FACTORIO_SETTINGS, "visibility.public")),
        ("username", "factorio.com user name", "text", ("json", FACTORIO_SETTINGS, "username")),
        ("token", "factorio.com token", "password", ("json", FACTORIO_SETTINGS, "token")),
    ]},
}
ALIASES = {"108600": "380870", "1890870": "1874900"}
# Games with no Steam app id (downloaded zips), recognised by their server program.
EXE_KEYS = {"terrariaserver.exe": "105600", "bedrock_server.exe": "bedrock", "factorio.exe": "factorio",
            "fxserver.exe": "fivem", "pathoftitansserver.exe": "pathoftitans", "tshock.server.exe": "tshock",
            # Round 136: standalone servers (no Steam app id)
            "mta server.exe": "mta", "omp-server.exe": "openmp", "ragemp-server.exe": "ragemp",
            "beammp-server.exe": "beammp", "altv-server.exe": "altv", "ddnet-server.exe": "ddnet"}


def _exe_name(srv: dict) -> str:
    """The server program's file name, lower case, as Windows names it ("bin/x64/factorio" -> factorio.exe)."""
    from core.game_catalog import windows_exe
    return str(windows_exe(srv.get("executable") or "") or "").replace("\\", "/").rsplit("/", 1)[-1].lower()


def source_cfg(srv: dict) -> Optional[str]:
    """Path of cfg/server.cfg for a Source engine server (srcds or CS2), else None."""
    from core import game_defaults as gd
    d = srv.get("directory") or ""
    app = str(srv.get("appId") or "")
    exe = str(srv.get("executable") or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
    if app == "730" or exe == "cs2.exe":
        return os.path.join(d, "game", "csgo", "cfg", "server.cfg")
    if not gd._is_srcds(srv):
        return None
    mod = get_arg(srv.get("launchArgs") or "", "game") or (gd.SOURCE.get(app) or ("",))[0] or \
        gd._source_mod(d)[0]
    return os.path.join(d, mod, "cfg", "server.cfg") if mod else None


def game_key(srv: dict) -> Optional[str]:
    if (srv.get("type") or "").lower() == "vintage-story":
        return "vintage-story"
    if not srv.get("appId") and _exe_name(srv) in EXE_KEYS:
        return EXE_KEYS[_exe_name(srv)]
    from core.minecraft import looks_minecraft
    if not srv.get("appId") and looks_minecraft(srv):
        return "minecraft"
    if srv.get("clusterId"):
        return None   # cluster-wide settings live in ARK Cluster Settings
    a = str(srv.get("appId") or "")
    a = ALIASES.get(a, a)
    if a in GAMES:
        return a
    return "source" if source_cfg(srv) else None


# --------------------------------------------------------------------------- #
# path placeholders
# --------------------------------------------------------------------------- #
def _pal_fill(d: str, path: str) -> None:
    """Palworld writes an empty PalWorldSettings.ini on its first start; the game's full list is in
    DefaultPalWorldSettings.ini. Copied when the file is missing or has no OptionSettings line, so the
    settings page isn't blank."""
    default = os.path.join(d, "DefaultPalWorldSettings.ini")
    if not os.path.isfile(default):
        return
    try:
        if os.path.isfile(path):
            with open(path, encoding="utf-8-sig", errors="replace") as fh:
                if re.search(r"(?im)^\s*OptionSettings\s*=", fh.read()):
                    return
        import shutil
        os.makedirs(os.path.dirname(path), exist_ok=True)
        shutil.copy2(default, path)
    except OSError:
        pass


def _resolve(srv: dict, path: str) -> str:
    d = srv.get("directory") or ""
    args = srv.get("launchArgs") or ""
    if "{data}" in path:
        from server_manager import vs_data_path
        path = path.replace("{data}", vs_data_path(srv))
    if "{pzini}" in path:
        cache = get_arg(args, "cachedir") or os.path.join(user_home(), "Zomboid")
        name = get_arg(args, "servername") or "servertest"
        path = os.path.join(rel_or_abs(d, cache), "Server", name + ".ini")
    if "{truckhome}" in path:           # Euro Truck / American Truck: -homedir, else Documents\<game>
        from core.game_defaults import TRUCK_HOMES
        from core import mods_common as _mc    # looked up at call time (no local name to shadow)
        home = get_arg(args, "homedir") or os.path.join(_mc.documents_dir(), TRUCK_HOMES.get(
            str(srv.get("appId") or ""), "Euro Truck Simulator 2"))
        path = path.replace("{truckhome}", rel_or_abs(d, home))
    if "{palini}" in path:
        path = os.path.join(d, "Pal", "Saved", "Config", "WindowsServer", "PalWorldSettings.ini")
        _pal_fill(d, path)
    if "{vrising}" in path:
        root = get_arg(args, "persistentDataPath")
        cands = [os.path.join(rel_or_abs(d, root), "Settings", "ServerHostSettings.json")] if root else []
        cands.append(os.path.join(d, "save-data", "Settings", "ServerHostSettings.json"))
        cands.append(os.path.join(d, "VRisingServer_Data", "StreamingAssets", "Settings", "ServerHostSettings.json"))
        path = next((c for c in cands if os.path.isfile(c)), cands[-1])
        if root and path == cands[-1] and os.path.isfile(path):
            # with -persistentDataPath the game reads <path>/Settings; Stunlock's guide copies both files
            # there. Writing into StreamingAssets changed the install's own template, which updates replace.
            import shutil
            want = os.path.join(rel_or_abs(d, root), "Settings")
            try:
                os.makedirs(want, exist_ok=True)
                for fn in ("ServerHostSettings.json", "ServerGameSettings.json"):
                    src = os.path.join(os.path.dirname(path), fn)
                    if os.path.isfile(src) and not os.path.isfile(os.path.join(want, fn)):
                        shutil.copy2(src, os.path.join(want, fn))
                path = os.path.join(want, "ServerHostSettings.json")
            except OSError:
                pass
    if "{unturned}" in path:
        m = re.search(r"(?i)\+\w*server/(\S+)", args)
        name = m.group(1) if m else None
        if not name:
            sd = os.path.join(d, "Servers")
            dirs = os.listdir(sd) if os.path.isdir(sd) else []
            name = dirs[0] if len(dirs) == 1 else "Tofu"
        path = path.replace("{unturned}", os.path.join(d, "Servers", name))
    if "{dst}" in path:
        root = get_arg(args, "persistent_storage_root") or os.path.join(documents_dir(), "Klei")
        path = path.replace("{dst}", os.path.join(root, get_arg(args, "conf_dir") or "DoNotStarveTogether",
                                                  get_arg(args, "cluster") or "Cluster_1"))
    if "{fivemcfg}" in path:
        m = re.search(r'(?i)(?:^|\s)\+exec\s+("([^"]*)"|(\S+))', args)
        path = (m.group(2) if m and m.group(2) is not None else (m.group(3) if m else None)) or "server.cfg"
    if "{sdtdcfg}" in path:             # 7 Days to Die: the file named by -configfile (owners copy it
        cfg = get_arg(args, "configfile") or "serverconfig.xml"   # so Steam updates don't overwrite it)
        path = path.replace("{sdtdcfg}", rel_or_abs(d, cfg))
    if "{srccfg}" in path:
        path = source_cfg(srv) or os.path.join(d, "cfg", "server.cfg")
    if "{sotf}" in path:
        root = get_arg(args, "userdatapath")
        path = os.path.join(rel_or_abs(d, root) if root else os.path.join(
            user_home(), "AppData", "LocalLow", "Endnight", "SonsOfTheForestDS"), "dedicatedserver.cfg")
    if "{abiotic}" in path:              # Abiotic Factor: one SandboxSettings.ini per world
        world = get_arg(args, "WorldSaveName") or "Cascade"
        path = os.path.join(d, "AbioticFactor", "Saved", "SaveGames", "Server", "Worlds", world,
                            "SandboxSettings.ini")
    if "{corekeeper}" in path:           # Core Keeper: -datapath, or the Windows user's LocalLow
        root = get_arg(args, "datapath")
        path = os.path.join(rel_or_abs(d, root) if root else os.path.join(
            user_home(), "AppData", "LocalLow", "Pugstorm", "Core Keeper", "DedicatedServer"), "ServerConfig.json")
    if "{secfg}" in path:
        root = get_arg(args, "path")
        path = os.path.join(rel_or_abs(d, root) if root else os.path.join(
            os.environ.get("APPDATA") or os.path.join(user_home(), "AppData", "Roaming"),
            "SpaceEngineersDedicated"), "SpaceEngineers-Dedicated.cfg")
    if "{empyrion}" in path:             # next to the DedicatedServer folder, or -dedicated <file>
        named = get_arg(args, "dedicated")
        if named:
            path = rel_or_abs(d, named)
        else:
            path = _first_file([os.path.join(r, "dedicated.yaml") for r in _roots(srv)])
    if "{mecfg}" in path:
        # -path, else the Windows user's AppData (where the console server keeps it, like Space
        # Engineers); a file already in ProgramData (the service setup) is used where it exists.
        root = get_arg(args, "path")
        name = "MedievalEngineers-Dedicated.cfg"
        if root:
            path = os.path.join(rel_or_abs(d, root), name)
        else:
            homes = [os.environ.get("APPDATA") or os.path.join(user_home(), "AppData", "Roaming")]
            if os.environ.get("PROGRAMDATA"):
                homes.append(os.environ["PROGRAMDATA"])
            path = _first_file([os.path.join(h, "MedievalEngineersDedicated", name) for h in homes])
    if "{exedir}" in path:               # the folder the server program is in
        exe = srv.get("executable") or ""
        own = os.path.dirname(rel_or_abs(d, exe)) if exe else d
        path = path.replace("{exedir}", own or d)
    if "{notd}" in path:                 # the egg's place first, then next to the program folder
        path = _first_file([os.path.join(d, "LF", "Saved", "Config", "ServerSettings.ini"),
                            os.path.join(d, "ServerSettings.ini")])
    if "{starbound}" in path:            # storage/ next to the win64 folder
        path = _first_file([os.path.join(r, "storage", "starbound_server.config") for r in _roots(srv)])
    if "{tshock}" in path:
        cfg = get_arg(args, "configpath")
        path = os.path.join(rel_or_abs(d, cfg) if cfg else os.path.join(d, "tshock"), "config.json")
    if "{config}" in path and str(srv.get("appId")) in ("1874900", "1890870") and not get_arg(args, "config"):
        path = path.replace("{config}", os.path.join(d, "config.json"))
    if "{config}" in path:
        cfg = get_arg(args, "config")
        default = "config.json" if str(srv.get("appId")) in ("1874900", "1890870") else (
            "serverDZ.cfg" if str(srv.get("appId")) == "223350" else "server.cfg")
        path = rel_or_abs(d, cfg or default)
    return rel_or_abs(d, path)


def _url_q_rx(key: str):
    """?KEY="value" or ?KEY=value on the map (group 1 = the whole value, group 2 = inside quotes)."""
    return re.compile(r'(?i)\?%s=("([^"]*)"|[^?\s"]*)' % re.escape(key))


_EXEC_RX = re.compile(r'(?i)(^|\s)-exec\s+"([^"]*)"')


def _exec_cmds(args: str):
    m = _EXEC_RX.search(args or "")
    return m, ([c.strip() for c in m.group(2).split(";") if c.strip()] if m else [])


def _roots(srv: dict) -> List[str]:
    """The server folder, then the folder above it, then the folder above the program's
    folder: games that keep their program in a sub folder (Empyrion's DedicatedServer,
    Starbound's win64) keep their settings one level up."""
    d = srv.get("directory") or ""
    out = [d, os.path.dirname(os.path.normpath(d))]
    exe = srv.get("executable") or ""
    if exe:
        full = rel_or_abs(d, exe)
        out.append(os.path.dirname(os.path.dirname(full)))
    seen, res = set(), []
    for r in out:
        k = os.path.normcase(os.path.normpath(r)) if r else ""
        if r and k not in seen:
            seen.add(k)
            res.append(r)
    return res or [d]


def _first_file(cands: List[str]) -> str:
    return next((c for c in cands if os.path.isfile(c)), cands[0] if cands else "")


# --------------------------------------------------------------------------- #
# readers / writers per kind
# --------------------------------------------------------------------------- #
_YAML_LINE = re.compile(r"^(\s*)(#\s*)?([A-Za-z_][\w.]*)\s*:\s?(.*)$")


def _yaml_find(lines: List[str], dotted: str):
    """(index, indent, commented, raw value) of Block.Key in a two-level YAML file such as
    Empyrion's dedicated.yaml, or (insert index, indent, None, None) when the key isn't there,
    or None when the block isn't."""
    block, _, key = dotted.partition(".")
    start = None
    for i, line in enumerate(lines):
        if re.match(r"^%s\s*:\s*(#.*)?$" % re.escape(block), line):
            start = i
            break
    if start is None:
        return None
    indent, end = None, len(lines)
    for j in range(start + 1, len(lines)):
        line = lines[j]
        if not line.strip():
            continue
        if not line[0].isspace() and not line.lstrip().startswith("#"):
            end = j
            break
        m = _YAML_LINE.match(line)
        if not m:
            continue
        if indent is None and not m.group(2):
            indent = m.group(1)
        if m.group(3) == key and len(m.group(1)) > 0:
            return j, m.group(1), bool(m.group(2)), m.group(4)
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    return end, indent or "    ", None, None


def _yaml_scalar(raw: str) -> str:
    raw = raw.strip()
    if raw[:1] in "\"'":
        q = raw[0]
        end = raw.find(q, 1)
        return raw[1:end] if end > 0 else raw[1:]
    return raw.split(" #", 1)[0].strip()


def _yaml_quote(value: str, typ: str) -> str:
    v = str(value)
    if typ == "int":
        return str(int(v))
    plain = (v and v == v.strip() and re.fullmatch(r"[A-Za-z0-9 _.\-]+", v)
             and v.lower() not in ("true", "false", "yes", "no", "null", "on", "off", "~")
             and not re.fullmatch(r"[\d.\-]+", v) and not v.startswith("-"))
    if plain:
        return v
    return '"%s"' % v.replace("\\", "\\\\").replace('"', '\\"')


def _json_load(p):
    from core import text_codec          # Assetto Corsa Competizione keeps its .json files in UTF-16
    return lenient_json(text_codec.read(p)[0])


def _json_jsonc_save(p, plan) -> bool:
    """A settings file with comments or trailing commas (valid for the game, not strict JSON): change
    just the values in its text, as the Settings tab does, so the comments and layout stay. A plain
    rewrite dropped every comment. False when the file is strict JSON (or the change can't be made
    in place) - then it is written the usual way."""
    if not os.path.isfile(p):
        return False
    from core import text_codec
    try:
        json.loads(text_codec.read(p)[0])
        return False
    except ValueError:
        pass
    try:
        from core import config_forms
        safe_write.backup(p)
        config_forms._save_jsonc(p, plan)
        return True
    except Exception as e:
        print("[WARN] keeping the comments in %s didn't work (%s) - writing it plainly" % (os.path.basename(p), e))
        return False


def _json_save(p, data):
    from core import text_codec
    enc = None
    if os.path.isfile(p):
        enc = text_codec.encoding_of(p)
        safe_write.backup(p)
    text = json.dumps(data, indent=2, ensure_ascii=False).replace("\n", os.linesep)
    if enc in (text_codec.UTF16, text_codec.UTF16_LE, text_codec.UTF8_BOM):
        safe_write.write_bytes(p, text_codec.encode(text, enc))      # keeps the file's own encoding
    else:
        safe_write.write_text(p, text)


def _tuple_parse(text: str) -> List[List[str]]:
    """Palworld (A=1,B="x,y",C=True) -> [[key, raw_value], ...] keeping order and quotes."""
    body = text.strip()
    if body.startswith("(") and body.endswith(")"):
        body = body[1:-1]
    out, cur, q, depth = [], "", False, 0
    for ch in body:
        if ch == '"':
            q = not q
        elif not q and ch == "(":
            depth += 1                  # CrossplayPlatforms=(Steam,Xbox,PS5,Mac) is one value
        elif not q and ch == ")" and depth:
            depth -= 1
        if ch == "," and not q and not depth:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur)
    pairs = []
    for item in out:
        k, _, v = item.partition("=")
        pairs.append([k.strip(), v.strip()])
    return pairs


FIRST_MAP = {"2430930": "TheIsland_WP?listen", "376030": "TheIsland?listen", "232130": "KF-BioticsLab",
             "808040": "/Game/Maps/WorldGame/WorldGame_Smalland", "824360": "CubeWorld_Light?listen"}


def _make_unreal_ini(path: str) -> None:
    """Unreal games read Saved/Config/WindowsServer/*.ini at start but some never write
    one themselves (Conan's Engine.ini), or only after a first start. An empty file there
    is safe - the game adds the rest - so settings can be chosen before the first start."""
    folder = os.path.dirname(path)
    norm = folder.replace("\\", "/").lower()
    if os.path.isfile(path) or not norm.endswith("/saved/config/windowsserver"):
        return
    game_root = os.path.dirname(os.path.dirname(os.path.dirname(folder)))      # <Game>/ next to Saved
    if not os.path.isdir(game_root):
        return                                      # the game isn't installed here
    os.makedirs(folder, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("")


def first_json(srv: dict):
    """The settings file a game needs before it can start at all, for the two games that
    don't make a usable one themselves. None for every other game."""
    app = ALIASES.get(str(srv.get("appId") or ""), str(srv.get("appId") or ""))
    name = str(srv.get("name") or "Tofu server")
    if app == "2465200":             # Sons of the Forest stops after writing its own default
        port = int(srv.get("port") or 8766)
        step = port - 8766 if 0 < port - 8766 < 1000 else 0   # a second server's query and blob ports move with it
        return {"IpAddress": "0.0.0.0", "GamePort": port, "QueryPort": 27016 + step, "BlobSyncPort": 9700 + step,
                "ServerName": name, "MaxPlayers": 8, "Password": "", "LanOnly": False, "SaveSlot": 1,
                "SaveMode": "Continue", "GameMode": "Normal", "SaveInterval": 600, "IdleDayCycleSpeed": 0.0,
                "IdleTargetFramerate": 5, "ActiveTargetFramerate": 60, "LogFilesEnabled": False,
                "TimestampLogFilenames": True, "SkipNetworkAccessibilityTest": True}
    if app == "1874900":             # Arma Reforger ships no config and makes none
        port = int(srv.get("port") or 2001)
        return {"bindPort": port, "publicPort": port, "a2s": {"address": "0.0.0.0", "port": 17777},
                "game": {"name": name, "password": "", "passwordAdmin": "",
                         "scenarioId": "{ECC61978EDCC2B5A}Missions/23_Campaign.conf", "maxPlayers": 32,
                         "visible": True, "gameProperties": {}, "mods": []}}
    return None


def _make_first_json(srv: dict, path: str) -> bool:
    data = first_json(srv)
    if data is None or os.path.isfile(path) or not os.path.isdir(srv.get("directory") or ""):
        return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    return True


SOTF_OWNERS = ("# To manage this server from inside the game, add the Steam ID of each owner below,\n"
               "# one per line. Lines starting with # are ignored.\n")


FACTORIO_DEFAULTS = {"name": "", "description": "", "tags": [], "max_players": 0,
                     "visibility": {"public": False, "lan": True}, "username": "", "password": "", "token": "",
                     "game_password": "", "require_user_verification": True, "autosave_interval": 10,
                     "autosave_slots": 5, "afk_autokick_interval": 0, "auto_pause": True, "only_admins_can_pause_the_game": True,
                     "autosave_only_on_server": True}


def factorio_saves(srv: dict) -> str:
    """Where Factorio keeps its saves. The zip version keeps them in its own folder unless
    config-path.cfg says to use the Windows user's AppData."""
    d = srv.get("directory") or ""
    try:
        with open(os.path.join(d, "config-path.cfg"), encoding="utf-8", errors="replace") as fh:
            system = re.search(r"(?im)^\s*use-system-read-write-data-directories\s*=\s*true", fh.read())
    except OSError:
        system = None
    if system:
        return os.path.join(os.environ.get("APPDATA") or os.path.join(user_home(), "AppData", "Roaming"),
                            "Factorio", "saves")
    return os.path.join(d, "saves")


def _make_factorio_settings(srv: dict, path: str) -> bool:
    """data/server-settings.json from the example Factorio ships. The example is public, which
    needs a factorio.com user name and token, so without them the copy is LAN only."""
    d = srv.get("directory") or ""
    if os.path.isfile(path) or not os.path.isdir(d):
        return False
    data = None
    example = os.path.join(d, "data", "server-settings.example.json")
    if os.path.isfile(example):
        try:
            data = _json_load(example)
        except (OSError, ValueError):
            data = None
    if not isinstance(data, dict):
        data = json.loads(json.dumps(FACTORIO_DEFAULTS))
    data["name"] = data.get("name") if data.get("name") and "Name of the game" not in str(data.get("name")) \
        else str(srv.get("name") or "Tofu server")
    if "Description of the game" in str(data.get("description") or ""):
        data["description"] = ""
    if not (data.get("username") and (data.get("token") or data.get("password"))):
        vis = data.get("visibility") if isinstance(data.get("visibility"), dict) else {}
        vis["public"] = False
        vis.setdefault("lan", True)
        data["visibility"] = vis
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    return True


def _make_factorio_map(srv: dict) -> Optional[str]:
    """Factorio's server loads the newest save and stops when there is none, so a new
    server gets a map made by the game itself (factorio --create). Returns its name."""
    import subprocess
    from core.game_catalog import windows_exe
    if "--start-server-load-latest" not in (srv.get("launchArgs") or ""):
        return None
    saves = factorio_saves(srv)
    if os.path.isdir(saves) and any(n.lower().endswith(".zip") for n in os.listdir(saves)):
        return None
    d = srv.get("directory") or ""
    exe = rel_or_abs(d, windows_exe(srv.get("executable") or "") or "")
    if not os.path.isfile(exe):
        return None
    os.makedirs(saves, exist_ok=True)
    target = os.path.join(saves, "Tofu.zip")
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    subprocess.run([exe, "--create", target], cwd=d, timeout=600, creationflags=flags,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return "Tofu.zip" if os.path.isfile(target) else None


def prepare(srv: dict) -> list:
    """Before a start: make the files the game can't start without. Returns notes.
    Sons of the Forest checks itself on every start and stops ("Please restart the server")
    each time one of three files is missing - its settings, its owners list and
    steam_appid.txt - so a new server needed three starts. All three are made here."""
    key = game_key(srv)
    notes = []
    if key == "298740":
        try:
            if _make_space_engineers_cfg(srv, _resolve(srv, "{secfg}")):
                notes.append("its settings file (SpaceEngineers-Dedicated.cfg)")
        except OSError:
            pass
    if key == "factorio":
        try:
            if _make_factorio_settings(srv, _resolve(srv, FACTORIO_SETTINGS)):
                notes.append("its settings file (server-settings.json)")
        except OSError:
            pass
        try:
            made = _make_factorio_map(srv)
            if made:
                notes.append("a new map (saves/%s)" % made)
        except Exception as e:      # the game's own message is clearer than a guess
            print("[WARN] Factorio map: %s" % e)
    if key in ("2465200", "1874900"):
        try:
            path = _resolve(srv, "{sotf}" if key == "2465200" else "{config}")
            if _make_first_json(srv, path):
                notes.append("its settings file (%s)" % os.path.basename(path))
            d = srv.get("directory") or ""
            if key == "2465200" and os.path.isdir(d):
                owners = os.path.join(os.path.dirname(path), "ownerswhitelist.txt")
                if os.path.isdir(os.path.dirname(path)) and not os.path.isfile(owners):
                    with open(owners, "w", encoding="utf-8") as fh:
                        fh.write(SOTF_OWNERS)
                appid = os.path.join(d, "steam_appid.txt")
                if not os.path.isfile(appid):
                    with open(appid, "w", encoding="ascii") as fh:
                        fh.write("1326470")              # the game's own id, as its start script writes it
        except OSError:
            pass
    try:
        notes += _first_files(srv, str(srv.get("appId") or ""))
    except Exception as e:      # never stop a start over a copy that can be made by hand
        print("[WARN] first files: %s" % e)
    return notes


# Games whose download holds a sample settings file that the server only reads under another
# name: (sample, the name the game reads). Copied once, never over the owner's own file.
SAMPLE_COPIES = {
    "261140": [("default_config.lua", "config.lua")],                                   # Just Cause 2 MP
    "3796810": [("NWX/Config/ExampleServerSettings.ini", "NWX/Config/ServerSettings.ini")],  # Nightingale
    "2227360": [("configs/default.json", "configs/server.json")],                       # Plains of Pain
}

# Arma reads its settings only from the file named by -config=, and ships none
ARMA_APPS = ("233780", "33905", "33935")


def _first_files(srv: dict, key: str) -> list:
    """Files a game needs before its first start that its download only ships as a sample or a zip."""
    d = srv.get("directory") or ""
    notes = []
    if not d or not os.path.isdir(d):
        return notes
    for sample, real in SAMPLE_COPIES.get(key, []):
        src, dst = os.path.join(d, *sample.split("/")), os.path.join(d, *real.split("/"))
        if os.path.isfile(src) and not os.path.exists(dst):
            import shutil
            shutil.copyfile(src, dst)
            notes.append("its settings file (%s, from the game's sample)" % real)
    if key == "374040":      # Portal Knights ships its server zipped
        notes += _unzip_portal_knights(d)
    if key in ARMA_APPS:
        cfg = _resolve(srv, "{config}")
        if not os.path.exists(cfg) and os.path.isdir(os.path.dirname(cfg)):
            name = re.sub(r'["\r\n]', "", str(srv.get("name") or "Tofu server"))
            with open(cfg, "w", encoding="utf-8") as fh:
                fh.write('// Server settings - Tofu made this file; change it on the Settings tab.\n'
                         'hostname = "%s";\nmaxPlayers = 32;\n' % name)
            notes.append("its settings file (%s)" % os.path.basename(cfg))
    return notes


def _unzip_portal_knights(d: str) -> list:
    import zipfile
    zpath = os.path.join(d, "dedicated_server.zip")
    target = os.path.join(d, "dedicated_server")
    if not os.path.isfile(zpath) or os.path.isfile(os.path.join(target, "pk_dedicated_server.exe")):
        return []
    with zipfile.ZipFile(zpath) as z:
        names = [n for n in z.namelist() if n and not n.endswith("/")]
        inside = all(n.replace("\\", "/").split("/", 1)[0].lower() == "dedicated_server" and "/" in n
                     for n in names)
        dest = d if inside else target
        root = os.path.realpath(dest)
        for n in names:
            out = os.path.realpath(os.path.join(dest, *n.replace("\\", "/").split("/")))
            if not out.startswith(root + os.sep):
                continue                      # a name that points outside the folder
            os.makedirs(os.path.dirname(out), exist_ok=True)
            with z.open(n) as src, open(out, "wb") as dst:
                dst.write(src.read())
    return ["the server program (unpacked from dedicated_server.zip)"]


def _toml_find(lines, dotted: str):
    """For "Section.Key" (or "key" at the top of the file): (line number, None) when the key is
    there, (None, where a new key goes) when only its section is, else None."""
    section, _, key = dotted.rpartition(".")
    cur, header, last = "", None, None
    seen = section == ""
    for i, line in enumerate(lines):
        t = line.strip()
        if t.startswith("["):
            if seen and cur == section:          # leaving the section: the key isn't in it
                return (None, last + 1 if last is not None else (header + 1 if header is not None else i))
            cur = t.strip("[]").strip()
            if cur == section:
                header, seen = i, True
            continue
        if cur != section or not t or t.startswith("#"):
            continue
        m = re.match(r'^("[^"]+"|[\w-]+)\s*=', t)
        if m and m.group(1).strip('"') == key:
            return (i, None)
        last = i
    if seen:
        return (None, last + 1 if last is not None else (header + 1 if header is not None else len(lines)))
    return None


def _toml_value(raw: str) -> str:
    v = raw.split("=", 1)[1].strip()
    if v.startswith('"'):
        end = v.find('"', 1)
        return v[1:end] if end > 0 else v.strip('"')
    if v.startswith("'"):
        end = v.find("'", 1)
        return v[1:end] if end > 0 else v.strip("'")
    return v.split("#", 1)[0].strip()


def _sii_line(lines, key: str):
    """(line number, value) of " key: value" in an SCS .sii file (Euro / American Truck)."""
    rx = re.compile(r'^\s*%s\s*:\s*("([^"]*)"|(\S*))' % re.escape(key), re.I)
    for i, line in enumerate(lines):
        m = rx.match(line)
        if m:
            return i, (m.group(2) if m.group(2) is not None else m.group(3))
    return None


def _settings_arg(args: str, key: str):
    """Match of " Key value" after -settings (group 1 = the value, quotes included)."""
    at = re.search(r"(?i)(^|\s)-settings(\s|$)", args or "")
    if not at:
        return None
    m = re.compile(r'(?i)\s%s\s+("[^"]*"|\S+)' % re.escape(key)).search(args, at.start())
    return m


def _space_engineers_worlds(cfg_path: str, element: str, value: str) -> None:
    """Once a Space Engineers world exists it carries its own copy of the session settings
    (Saves/<world>/Sandbox_config.sbc), which wins over the server's settings file."""
    saves = os.path.join(os.path.dirname(cfg_path), "Saves")
    if not os.path.isdir(saves):
        return
    from xml.sax.saxutils import escape
    for name in os.listdir(saves):
        p = os.path.join(saves, name, "Sandbox_config.sbc")
        if not os.path.isfile(p):
            continue
        try:
            with open(p, encoding="utf-8-sig") as fh:
                text = fh.read()
            m = _XML_EL(element).search(text)
            if m:
                safe_write.write_text(p, text[:m.start()] + "<%s>%s</%s>" % (element, escape(str(value)), element)
                                      + text[m.end():])
        except OSError:
            pass


def _XML_EL(name: str):
    """<Name>text</Name> (group 1 = text) or the empty <Name />."""
    return re.compile(r"<%s>([^<]*)</%s>|<%s\s*/>" % (re.escape(name), re.escape(name), re.escape(name)))


SE_FIRST_CFG = """<?xml version="1.0"?>
<MyConfigDedicated xmlns:xsd="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <SessionSettings>
    <GameMode>Survival</GameMode>
    <MaxPlayers>4</MaxPlayers>
    <OnlineMode>PUBLIC</OnlineMode>
  </SessionSettings>
  <LoadWorld />
  <IP>0.0.0.0</IP>
  <SteamPort>%(steam)d</SteamPort>
  <ServerPort>%(port)d</ServerPort>
  <AsteroidAmount>0</AsteroidAmount>
  <Administrators />
  <Banned />
  <GroupID>0</GroupID>
  <ServerName>%(name)s</ServerName>
  <WorldName>%(name)s</WorldName>
  <PauseGameWhenEmpty>false</PauseGameWhenEmpty>
  <IgnoreLastSession>false</IgnoreLastSession>
  <PremadeCheckpointPath>%(world)s</PremadeCheckpointPath>
</MyConfigDedicated>
"""


def _make_space_engineers_cfg(srv: dict, path: str) -> bool:
    """Space Engineers stops at once ("Premade world not found") without a settings file
    that names a world to start from. Only for a server with its own -path folder."""
    from xml.sax.saxutils import escape
    d = srv.get("directory") or ""
    worlds = os.path.join(d, "Content", "CustomWorlds")
    if os.path.isfile(path) or not get_arg(srv.get("launchArgs") or "", "path") or not os.path.isdir(worlds):
        return False
    names = sorted(n for n in os.listdir(worlds) if os.path.isdir(os.path.join(worlds, n)))
    if not names:
        return False
    world = "Star System" if "Star System" in names else names[0]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        port = int(srv.get("port") or 27016)
        step = port - 27016 if 0 < port - 27016 < 1000 else 0     # a second server's Steam port moves with it
        fh.write(SE_FIRST_CFG % {"port": port, "steam": 8766 + step,
                                 "name": escape(str(srv.get("name") or "Tofu server")),
                                 "world": escape(os.path.join(worlds, world))})    # full path: a relative one isn't found
    return True


def _root_attr(path: str, name: str):
    """Match of name="value" on the first element of an XML file (group 2 = the value)."""
    with open(path, encoding="utf-8-sig", errors="replace") as fh:
        text = fh.read()
    start = text.find("?>") + 2 if "?>" in text else 0
    m = re.search(r"<[A-Za-z][\w.-]*([^>]*)>", text[start:], re.S)
    if not m:
        return None
    # either quote style: files Tofu saved before used 'Bob"s' for a value with a "
    a = re.search(r'(\s%s=)(["\'])(.*?)\2' % re.escape(name), m.group(1), re.S)
    if not a:
        return None
    base = start + m.start(1)
    pick = lambda g: 3 if g == 2 else g

    class _M:                                    # positions in the whole file; group 2 = the value
        def start(self, g):
            return base + a.start(pick(g))

        def end(self, g):
            return base + a.end(pick(g))

        def group(self, g):
            return a.group(pick(g))
    return _M()


def _xml_unescape(v):
    from xml.sax.saxutils import unescape
    return None if v is None else unescape(v, {"&quot;": '"', "&apos;": "'"})


def _xml_quoted(value) -> str:
    """An XML attribute value, always in double quotes (" written as &quot;)."""
    from xml.sax.saxutils import escape
    return '"%s"' % escape(str(value), {'"': "&quot;"})


def _convar_rx(name: str):
    """A FiveM server.cfg line "[set|sets|setr ]name value" (group 1 = the set word, group 2 = the value)."""
    return re.compile(r'(?i)^\s*((?:set[sr]?\s+)?)%s\s+(.*?)\s*$' % re.escape(name))


def _where(srv, where):
    if where[0] == "launch" and where[1] == "{maxplayers}":      # CS2 wants -maxplayers, srcds +maxplayers
        cs2 = str(srv.get("appId") or "") == "730"
        return ("launch", "-maxplayers" if cs2 else "+maxplayers", " ")
    if where[0] == "launch" and where[1] == "-players" and _terraria(srv) \
            and re.search(r"(?i)(^|\s)-maxplayers\b", srv.get("launchArgs") or ""):
        # Terraria takes either: the Startup form writes -maxplayers, Quick Settings -players. One line
        # with both showed two numbers, and the game used -players. The one on the line is used.
        return ("launch", "-maxplayers", " ")
    return where


def _terraria(srv) -> bool:
    exe = str(srv.get("executable") or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
    return str(srv.get("appId") or "") in ("105600", "1281930") or exe in (
        "terrariaserver.exe", "terrariaserver", "tshock.server.exe", "tmodloaderserver.exe", "start-tmodloaderserver.bat")


# A setting the game takes from a file and from a launch option, where the launch option wins:
# when the option is on the line, Quick Settings shows and changes that one too, so the two never
# disagree (Satisfactory's Startup form and Palworld's -players= against their settings files).
LINE_WINS = {
    ("1690800", "MaxPlayers"): "-ini:Game:[/Script/Engine.GameSession]:MaxPlayers",
    ("2394010", "ServerPlayerMaxNum"): "-players",
}


def _line_wins(srv, where):
    flag = LINE_WINS.get((str(srv.get("appId") or ""), str(where[-1])))
    if not flag:
        return None
    from core import launch_catalog as _lc
    if _lc.read(srv.get("launchArgs") or "", ("arg", flag, "=")) in (None, ""):
        return None
    return flag


def read_value(srv, where):
    flag = _line_wins(srv, where)
    if flag:
        from core import launch_catalog as _lc
        return _lc.read(srv.get("launchArgs") or "", ("arg", flag, "="))
    return _read_value(srv, where)


def write_value(srv, where, value, typ):
    flag = _line_wins(srv, where)
    try:
        out = _write_value(srv, where, value, typ)
    except FileNotFoundError:
        if not flag or str(value) == "":
            raise
        from core import launch_catalog as _lc      # the file comes later; the option that counts is set now
        return ("args", _lc.write(srv.get("launchArgs") or "", ("arg", flag, "="), str(value)))
    if flag and str(value) != "":
        from core import launch_catalog as _lc
        base = out[1] if out and out[0] == "args" else (srv.get("_also_args") or srv.get("launchArgs") or "")
        new = _lc.write(base, ("arg", flag, "="), str(value))
        if out and out[0] == "args":
            return ("args", new)
        srv["_also_args"] = new
    return out


def _read_value(srv, where):
    where = _where(srv, where)
    kind = where[0]
    args = srv.get("launchArgs") or ""
    if kind == "launch":
        return get_arg(args, where[1])
    if kind == "ark_url":
        m = re.search(r"[?&]%s=([^?&\s]*)" % re.escape(where[1]), args, re.I)
        return m.group(1) if m else None
    if kind == "settings_arg":
        m = _settings_arg(args, where[1])
        return None if not m else m.group(1).strip('"')
    if kind == "url_q":
        m = _url_q_rx(where[1]).search(args)
        return None if not m else (m.group(2) if m.group(2) is not None else m.group(1))
    if kind == "exec":
        for c in _exec_cmds(args)[1]:
            name, _, val = c.partition(" ")
            if name.lower() == where[1].lower():
                return val.strip()
        return None
    if kind == "ark_name":                  # the launch line wins when the name is there
        m = re.search(r"[?&]SessionName=([^?&\s]*)", args, re.I)
        if m:
            return m.group(1)
        path = _resolve(srv, where[1])
        vals = ini_get(path, "SessionSettings", "SessionName") if os.path.isfile(path) else None
        return vals[-1] if vals else None
    path = _resolve(srv, where[1])
    if not os.path.isfile(path):
        return None
    if kind == "xml_attr":
        m = _root_attr(path, where[2])
        return _xml_unescape(m.group(2)) if m else None
    if kind == "xml_el":
        from xml.sax.saxutils import unescape
        with open(path, encoding="utf-8-sig", errors="replace") as fh:
            m = _XML_EL(where[2]).search(fh.read())
        return None if not m else unescape(m.group(1) or "")
    if kind == "json":
        cur = _json_load(path)
        for part in where[2].split("."):
            if not isinstance(cur, dict):
                return None
            cur = cur.get(part)
        if isinstance(cur, bool):
            return "true" if cur else "false"
        return None if cur is None else str(cur)
    if kind == "ini":
        vals = ini_get(path, where[2], where[3])
        if vals and len(where) > 4 and where[4]:
            return vals[-1].strip().strip('"')
        from core import java_props
        if vals and java_props.applies(srv, path):
            return java_props.unescape(vals[-1])
        return vals[-1] if vals else None
    if kind == "ini_tuple":
        vals = ini_get(path, where[2], where[3])
        for k, v in _tuple_parse(vals[-1] if vals else ""):
            if k == where[4]:
                return v.strip('"')
        return None
    if kind == "xml_prop":
        text = "\n".join(_read_lines(path))
        from core.xml_comments import blank
        m = re.search(r'<property\s+name="%s"\s+value=(["\'])(.*?)\1' % re.escape(where[2]), blank(text), re.S)
        return _xml_unescape(text[m.start(2):m.end(2)]) if m else None
    if kind == "cfg":
        for line in _read_lines(path):
            m = re.match(r'^\s*%s\b\s*(?:=\s*)?"?([^";]*)"?\s*;?' % re.escape(where[2]), line, re.I)
            if m and not line.strip().startswith("//"):
                return m.group(1).strip()
        return None
    if kind == "convar":
        rx = _convar_rx(where[2])
        for line in _read_lines(path):
            m = rx.match(line)
            if m:
                return m.group(2).strip().strip('"')
        return None
    if kind == "kv":
        for line in _read_lines(path):
            k, eq, v = line.strip().partition("=")
            if eq and not line.strip().startswith("//") and k.strip().lower() == where[2].lower():
                return v.strip().strip('"')
        return None
    if kind == "toml":
        lines = _read_lines(path)
        hit = _toml_find(lines, where[2])
        return None if not hit or hit[0] is None else _toml_value(lines[hit[0]])
    if kind == "sii":
        m = _sii_line(_read_lines(path), where[2])
        return None if not m else m[1]
    if kind == "dat":
        for line in _read_lines(path):
            k, _, v = line.strip().partition(" ")
            if k.lower() == where[2].lower():
                return v.strip()
        return None
    if kind == "yaml":
        hit = _yaml_find(_read_lines(path), where[2])
        if not hit or hit[2] is None or hit[2]:          # missing, or "# Key: x" (switched off)
            return None if not hit or hit[2] is None else ""
        return _yaml_scalar(hit[3])
    return None


def _write_value(srv, where, value, typ):
    where = _where(srv, where)
    kind = where[0]
    args = srv.get("launchArgs") or ""
    if kind == "launch":
        sep = where[2]
        name = where[1]
        prefix = "--" if name.startswith("--") else (name[0] if name[0] in "+-" else "-")
        out = set_arg(args, name, value if value != "" else None, sep=sep, prefix=prefix)
        if _terraria(srv) and name.lower() in ("-players", "-maxplayers"):
            other = "-maxplayers" if name.lower() == "-players" else "-players"
            out = set_arg(out, other, None, sep=" ", prefix="-")        # one player limit on the line
        return ("args", out)
    if kind == "ark_url":
        key = where[1]
        from core import game_defaults as _gd
        lead = (_gd.PREFIX.get(str(srv.get("appId") or "")) or ("",))[0]
        if lead and not lead.startswith(("-", "+")) and (not args.strip() or args.lstrip().startswith(("-", "+"))):
            args = _gd.required(dict(srv, launchArgs=args))[0]      # the map line the game starts with
        if re.search(r"[?&]%s=" % re.escape(key), args, re.I):
            args = re.sub(r"([?&])%s=[^?&\s]*" % re.escape(key), lambda m: m.group(1) + key + "=" + value, args,
                          count=1, flags=re.I)
        else:
            if not args.strip() or args.lstrip().startswith(("-", "+")):   # no map yet: the game's usual one
                first = FIRST_MAP.get(ALIASES.get(str(srv.get("appId") or ""), str(srv.get("appId") or "")))
                if first:
                    args = (first + " " + args).strip()
            head = ""
            if args.lower().startswith("server ") and len(args.split(" ", 2)) > 1:
                head, args = "server ", args[len("server "):]          # Unreal 2 games: "server <map>?options"
            parts = args.split(" ", 1)
            if "?" in parts[0] or (parts[0] and not parts[0].startswith("-")):
                adm = re.search(r"\?ServerAdminPassword=", parts[0], re.I)
                if adm and key.lower() != "serveradminpassword":
                    # ASA can miss ?ServerAdminPassword when other ?options follow it: keep it last
                    parts[0] = parts[0][:adm.start()] + "?%s=%s" % (key, value) + parts[0][adm.start():]
                else:
                    parts[0] += "?%s=%s" % (key, value)
                args = head + " ".join(parts)
            else:
                raise ValueError("The launch options don't start with a map (e.g. TheIsland_WP?listen), "
                                 "so Tofu can't add %s. Add the map first in Settings." % key)
        return ("args", args)
    if kind == "url_q":
        value = str(value).strip()
        if re.search(r'["?]', value):
            raise ValueError("That can't contain quotes or ?")
        rx = _url_q_rx(where[1])
        new = ('?%s="%s"' % (where[1], value)) if value else ""
        if rx.search(args):
            args = rx.sub(lambda m: new, args, count=1)
        elif value:
            first = FIRST_MAP.get(str(srv.get("appId") or ""))
            if not args.strip() or args.lstrip().startswith(("-", "+")):
                args = ((first or "") + " " + args).strip()
            m = re.match(r'^(?:"[^"]*"|[^\s"])+', args)          # the map and its ?options
            if not m or m.group(0).startswith("-"):
                raise ValueError("The launch options don't start with the map, so Tofu can't add %s." % where[1])
            args = args[:m.end()] + new + args[m.end():]
        return ("args", args)
    if kind == "exec":
        value = str(value).strip()
        if re.search(r'[";]', value):
            raise ValueError("That can't contain quotes or ;")
        m, cmds = _exec_cmds(args)
        out, done = [], False
        for c in cmds:
            if c.partition(" ")[0].lower() == where[1].lower():
                if value and not done:
                    out.append("%s %s" % (where[1], value))
                done = True
            else:
                out.append(c)
        if value and not done:
            out.append("%s %s" % (where[1], value))
        block = '-exec "%s"' % ";".join(out) if out else ""
        if m:
            args = (args[:m.start()] + m.group(1) + block + args[m.end():]).strip()
        elif block:
            args = (args + " " + block).strip()
        return ("args", re.sub(r"\s{2,}", " ", args))
    if kind == "settings_arg":             # "-settings Key value Key value ..." at the end of the line
        value = str(value).strip()
        if '"' in value:
            raise ValueError("That can't contain quotes")
        if not re.search(r"(?i)(^|\s)-settings(\s|$)", args):
            from core import game_defaults
            args = game_defaults.required(dict(srv, launchArgs=args))[0]
            if not re.search(r"(?i)(^|\s)-settings(\s|$)", args):
                args = (args + " -settings").strip()
        m = _settings_arg(args, where[1])
        shown = '"%s"' % value if re.search(r"\s", value) else value
        if m:
            args = (args[:m.start()] + ((" %s %s" % (where[1], shown)) if value else "") + args[m.end():]).strip()
        elif value:
            args = "%s %s %s" % (args, where[1], shown)
        return ("args", re.sub(r"\s{2,}", " ", args))
    if kind == "ark_name":
        value = str(value).strip()
        if re.search(r'[?&"]', value):
            raise ValueError("The server name can't contain ? & or quotes")
        if not re.search(r"\s", value):
            return write_value(srv, ("ark_url", "SessionName"), value, typ)     # one word: the launch line
        # a name with spaces: the settings file, and off the launch line, which would win over
        # the file and cuts the name at the first space
        path = _resolve(srv, where[1])
        _make_unreal_ini(path)
        if not os.path.isfile(path):
            raise FileNotFoundError("GameUserSettings.ini doesn't exist yet. Install the game first.")
        ini_set(path, "SessionSettings", "SessionName", value)
        srv["_also_args"] = re.sub(r"\?SessionName=[^?&\s]*", "", args, flags=re.I)
        return ("file", path)
    path = _resolve(srv, where[1])
    if kind == "ini":
        _make_unreal_ini(path)
        ref = os.path.join(os.path.dirname(path), "REF_" + os.path.basename(path))
        if where[1] == HUMANITZ_INI and not os.path.isfile(path) and os.path.isfile(ref):
            shutil.copy2(ref, path)
    if kind == "json" and not os.path.isfile(path):
        _make_first_json(srv, path)
        if os.path.isfile(path + ".template"):            # Eco ships Network.eco.template
            shutil.copy2(path + ".template", path)
    if kind == "kv" and where[1] == "app.cfg" and not os.path.isfile(path) \
            and str(srv.get("appId") or "") == "2915550" and os.path.isdir(os.path.dirname(path)):
        with open(path, "w", encoding="utf-8") as fh:      # Foundry: the owner makes app.cfg
            fh.write("")
    if kind == "ini" and where[1] == CRAFTOPIA_INI and where[3] == "serverPassword" \
            and str(value) and not re.fullmatch(r"\d{8}", str(value)):
        raise ValueError("Craftopia's password must be 8 digits")
    if kind == "ini" and where[1] == RW_PROPS and not os.path.isfile(path):
        example = os.path.join(os.path.dirname(path), "server.example.properties")
        if os.path.isfile(example):
            shutil.copy2(example, path)
    if kind == "ini_tuple" and not os.path.isfile(path):
        default = os.path.join(srv.get("directory") or "", "DefaultPalWorldSettings.ini")
        if os.path.isfile(default):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            shutil.copy2(default, path)
    if kind == "cfg" and not os.path.isfile(path) and os.path.basename(os.path.dirname(path)).lower() == "cfg" \
            and os.path.isdir(os.path.dirname(path)):
        with open(path, "w", encoding="utf-8") as fh:      # Source games don't ship a server.cfg
            fh.write("// Server settings - the game runs this file every time a map starts.\n")
    if where[1] in MADE_BY_TOFU and not os.path.isfile(path) and os.path.isdir(os.path.dirname(path)):
        with open(path, "w", encoding="utf-8") as fh:     # the game never makes these itself
            fh.write(MADE_BY_TOFU[where[1]])
    if not os.path.isfile(path):
        raise FileNotFoundError("%s doesn't exist yet. Start the server once so it creates its config, then "
                                "try again." % os.path.basename(path))
    if kind == "json":
        data = _json_load(path)
        cur = data
        parts = where[2].split(".")
        for part in parts[:-1]:
            cur = cur.setdefault(part, {})
        old = cur.get(parts[-1])
        if typ == "int":
            v = int(value)
        elif typ == "bool" or isinstance(old, bool):
            v = str(value).lower() in ("1", "true", "yes", "on")
        else:
            v = value
        cur[parts[-1]] = v
        plan = [({"id": json.dumps(parts)}, v, str(v))]
        if where[1] == "{tshock}" and where[2] == "Settings.ServerName":
            cur["UseServerName"] = bool(str(value))          # TShock shows the world's name otherwise
            plan.append(({"id": json.dumps(parts[:-1] + ["UseServerName"])}, bool(str(value)), ""))
        if not _json_jsonc_save(path, plan):
            _json_save(path, data)
        if where[1] == "{tshock}" and where[2] == "Settings.MaxSlots":
            args = srv.get("launchArgs") or ""                # -maxplayers on the launch line wins
            for flag in ("maxplayers", "players"):
                if get_arg(args, flag) is not None:
                    srv["_also_args"] = set_arg(args, flag, str(v), sep=" ")
                    break
    elif kind == "ini":
        quoted = len(where) > 4 and where[4] and typ in ("text", "password")
        craftopia_pw = where[1] == CRAFTOPIA_INI and where[3] == "serverPassword"
        from core import java_props
        if java_props.applies(srv, path):
            value = java_props.escape(value)     # what Minecraft reads back as the value typed
        if str(value) or not craftopia_pw:     # Craftopia: no password = usePassword=0, PIN kept
            ini_set(path, where[2], where[3], '"%s"' % str(value).replace('"', "") if quoted else str(value))
        if craftopia_pw:
            ini_set(path, "Host", "usePassword", "1" if str(value) else "0")
        if where[1] == ISLE_INI and where[3] == "ServerPassword":
            ini_set(path, where[2], "bServerPassword", "true" if str(value) else "false")
    elif kind == "ini_tuple":
        vals = ini_get(path, where[2], where[3])
        pairs = _tuple_parse(vals[-1] if vals else "")
        quoted = typ in ("text", "password")
        newv = '"%s"' % str(value).replace('"', "") if quoted else str(value)
        for p in pairs:
            if p[0] == where[4]:
                p[1] = newv
                break
        else:
            pairs.append([where[4], newv])
        ini_set(path, where[2], where[3], "(" + ",".join("%s=%s" % (k, v) for k, v in pairs) + ")")
    elif kind == "xml_el":
        from xml.sax.saxutils import escape
        with open(path, encoding="utf-8-sig") as fh:
            text = fh.read()
        new = "<%s>%s</%s>" % (where[2], escape(str(value)), where[2]) if str(value) != "" else "<%s />" % where[2]
        m = _XML_EL(where[2]).search(text)
        if m:
            text = text[:m.start()] + new + text[m.end():]
        else:
            end = text.rstrip().rfind("</")
            if end < 0:
                raise ValueError("%s isn't in a form Tofu understands" % os.path.basename(path))
            text = text[:end] + "  " + new + "\n" + text[end:]
        safe_write.backup(path)
        safe_write.write_text(path, text)
        if where[1] == "{secfg}" and where[2] == "MaxPlayers":
            _space_engineers_worlds(path, where[2], value)
    elif kind == "xml_attr":
        m = _root_attr(path, where[2])
        with open(path, encoding="utf-8-sig") as fh:
            text = fh.read()
        if m:
            text = text[:m.start(2) - 1] + _xml_quoted(value) + text[m.end(2) + 1:]
        else:
            r = re.search(r"<[A-Za-z][\w.-]*", text[text.find("?>") + 2 if "?>" in text else 0:])
            if not r:
                raise ValueError("%s isn't in a form Tofu understands" % os.path.basename(path))
            at = (text.find("?>") + 2 if "?>" in text else 0) + r.end()
            text = text[:at] + " %s=%s" % (where[2], _xml_quoted(value)) + text[at:]
        safe_write.backup(path)
        safe_write.write_text(path, text)
    elif kind == "xml_prop":
        with open(path, encoding="utf-8-sig") as fh:
            text = fh.read()
        rx = re.compile(r'(<property\s+name="%s"\s+value=)(["\']).*?\2' % re.escape(where[2]), re.S)
        from core.xml_comments import blank
        hit = rx.search(blank(text))                # never the copy inside a <!-- --> comment
        if hit:
            text = text[:hit.start()] + hit.group(1) + _xml_quoted(value) + text[hit.end():]
        else:
            if "</ServerSettings>" not in text:
                raise ValueError("%s isn't in a form Tofu understands" % os.path.basename(path))
            text = re.sub(r"(</ServerSettings>)", lambda m: '\t<property name="%s" value=%s />\n%s'
                          % (where[2], _xml_quoted(value), m.group(1)), text, count=1)
        safe_write.backup(path)
        safe_write.write_text(path, text)
    elif kind == "cfg":
        lines = _read_lines(path)
        num = typ == "int"
        # Arma / DayZ want key = value; - Source games key "value". Chosen by the game, not by the folder
        # name: DayZ kept in a folder named cfg got Source lines and wouldn't start.
        try:
            from core.config_forms import _cfg_eq_style
            eq = _cfg_eq_style(srv, path)
        except Exception:
            eq = os.path.basename(os.path.dirname(path)).lower() != "cfg"
        clean = str(value).replace('"', "'")           # a " inside ends the value early in both styles
        if not eq:
            new = '%s "%s"' % (where[2], clean)
        else:
            new = "%s = %s;" % (where[2], value if num else '"%s"' % clean)
        rx = re.compile(r'^\s*%s\b' % re.escape(where[2]), re.I)
        for i, line in enumerate(lines):
            if rx.match(line) and not line.strip().startswith("//"):
                tail = re.search(r'\s*//[^"]*$', line)      # a comment at the end of the line stays
                lines[i] = new + (tail.group(0) if tail else "")
                break
        else:
            lines.append(new)
        _write_lines(path, lines)
    elif kind == "convar":
        lines = _read_lines(path)
        rx = _convar_rx(where[2])
        text = '"%s"' % str(value).replace('"', "") if typ in ("text", "password") else str(value)
        for i, line in enumerate(lines):
            m = rx.match(line)
            if m:
                lines[i] = "%s%s %s" % (m.group(1), where[2], text)
                break
        else:
            lines.append("%s %s" % (where[2], text))
        _write_lines(path, lines)
    elif kind == "kv":
        lines = _read_lines(path)
        sep = where[4] if len(where) > 4 else "="
        new = "%s%s%s" % (where[2], sep, '"%s"' % str(value).replace('"', "") if where[3] else value)
        for i, line in enumerate(lines):
            k, eq, _ = line.strip().partition("=")
            if eq and not line.strip().startswith("//") and k.strip().lower() == where[2].lower():
                lines[i] = new
                break
        else:
            lines.append(new)
        _write_lines(path, lines)
        args = srv.get("launchArgs") or ""
        if where[1] == SQUAD_CFG and where[2] == "MaxPlayers" and re.search(r"(?i)\bFIXEDMAXPLAYERS=\d+", args):
            srv["_also_args"] = re.sub(r"(?i)\b(FIXEDMAXPLAYERS=)\d+", lambda m: m.group(1) + str(value), args)
    elif kind == "yaml":
        lines = _read_lines(path)
        hit = _yaml_find(lines, where[2])
        if hit is None:
            raise ValueError("%s has no %s: section" % (os.path.basename(path), where[2].partition(".")[0]))
        i, indent, commented, _ = hit
        key = where[2].partition(".")[2]
        if str(value) == "" and typ == "password":
            new = "%s# %s: " % (indent, key)          # Empyrion: a commented-out password = none
        else:
            new = "%s%s: %s" % (indent, key, _yaml_quote(value, typ))
        if commented is None:
            lines.insert(i, new)
        else:
            lines[i] = new
        _write_lines(path, lines)
    elif kind == "toml":
        if '"' in str(value) or "\n" in str(value):
            raise ValueError("That can't contain quotes or line breaks")
        lines = _read_lines(path)
        section, _, key = where[2].rpartition(".")
        if typ in ("int",) and re.fullmatch(r"-?\d+", str(value)):
            shown = str(value)
        elif str(value).lower() in ("true", "false") and typ not in ("text", "password"):
            shown = str(value).lower()
        else:
            shown = '"%s"' % value
        hit = _toml_find(lines, where[2])
        if hit and hit[0] is not None:
            i = hit[0]
            m = re.match(r'^(\s*(?:"[^"]+"|[\w-]+)\s*=\s*)', lines[i])
            c = re.search(r'\s+#[^"]*$', lines[i])
            lines[i] = m.group(1) + shown + (c.group(0) if c else "")
        elif hit:
            lines.insert(hit[1], "%s = %s" % (key, shown))
        else:
            if lines and lines[-1].strip():
                lines.append("")
            lines += ["[%s]" % section, "%s = %s" % (key, shown)]
        _write_lines(path, lines)
    elif kind == "sii":
        if '"' in str(value):
            raise ValueError("That can't contain quotes")
        lines = _read_lines(path)
        hit = _sii_line(lines, where[2])
        quoted = typ not in ("int",) and not re.fullmatch(r"-?\d+", str(value)) or typ in ("text", "password")
        shown = '"%s"' % value if quoted else str(value)
        if hit:
            i = hit[0]
            indent = re.match(r"^\s*", lines[i]).group(0)
            lines[i] = "%s%s: %s" % (indent, where[2], shown)
        else:
            # The keys live in the "server_config : _nameless.x {" block, not in the outer
            # SiiNunit braces, so the new line goes before that block's own "}".
            start = next((i for i, l in enumerate(lines)
                          if ":" in l and l.rstrip().endswith("{")), None)
            end = None
            if start is not None:
                end = next((i for i in range(start + 1, len(lines)) if lines[i].strip() == "}"), None)
            if end is None:
                raise ValueError("%s isn't in a form Tofu understands" % os.path.basename(path))
            keyed = [l for l in lines[start + 1:end] if re.match(r"^\s*\w[\w\[\]]*\s*:", l)]
            indent = re.match(r"^\s*", keyed[-1]).group(0) if keyed else " "
            lines.insert(end, "%s%s: %s" % (indent, where[2], shown))
        _write_lines(path, lines)
    elif kind == "dat":
        lines = _read_lines(path)
        for i, line in enumerate(lines):
            if line.strip().partition(" ")[0].lower() == where[2].lower():
                lines[i] = "%s %s" % (where[2], value)
                break
        else:
            lines.append("%s %s" % (where[2], value))
        _write_lines(path, lines)
    return ("file", path)


# --------------------------------------------------------------------------- #
def max_players(srv: dict) -> Optional[int]:
    """The "Max players" value from the game's own settings, when Tofu knows where it is."""
    key = game_key(srv)
    spec = GAMES.get(key) if key else None
    for f in (spec or {}).get("fields", []):
        if f[1] == "Max players":
            try:
                v = read_value(srv, f[3])
                return int(str(v).strip().strip('"')) if v not in (None, "") else None
            except Exception:
                return None
    return None


def _cluster_current(srv: dict) -> list:
    """A cluster map's name, password and player limit as it runs them - from its launch
    options first, then GameUserSettings.ini - so the checklist can show them. Read only:
    changes go through ARK Cluster Settings so every map stays in step."""
    a = str(srv.get("appId") or "")
    g = GAMES.get(ALIASES.get(a, a))
    out = []
    for fkey, label, typ, where in (g or {}).get("fields") or []:
        try:
            val = read_value(srv, where)
        except Exception:
            val = None
        f = {"key": fkey, "label": label, "type": typ if isinstance(typ, str) else "select"}
        if f["type"] == "password":
            f["value"], f["has_value"] = "", bool(val)
        else:
            f["value"] = "" if val is None else val
        out.append(f)
    return out


def get(mgr, server_id: str) -> dict:
    srv = mgr.get_server(server_id)
    if not srv:
        raise ValueError("Server not found")
    key = game_key(srv)
    if not key:
        if srv.get("clusterId"):
            return {"supported": False, "note": "ARK cluster maps share their settings - use ARK Cluster Settings.",
                    "fields": [], "cluster": True, "current": _cluster_current(srv)}
        from core import auto_settings      # the usual settings, found in the game's own files
        return auto_settings.get(mgr, server_id)
    g = GAMES[key]
    fields = []
    try:
        from core import config_forms
        waiting = config_forms.pending(mgr, server_id).get(QUEUE_ID) or {}
    except Exception:
        waiting = {}
    for fkey, label, typ, where in g["fields"]:
        try:
            val = read_value(srv, where)
            err = None
        except Exception as e:
            val, err = None, str(e)[:120]
        if fkey in waiting:
            val, err = waiting[fkey], None
        if fkey in g.get("only_if_present", ()) and val in (None, "") and not err:
            continue
        f = {"key": fkey, "label": label, "type": typ if isinstance(typ, str) else "select"}
        if not isinstance(typ, str):
            f["choices"] = [c if isinstance(c, list) else [c, c.title()] for c in typ]
        if f["type"] == "password":
            f["value"] = ""
            f["has_value"] = bool(val)
        else:
            f["value"] = "" if val is None else val
        if err:
            f["error"] = err
        if fkey in waiting:
            f["pending"] = True        # saved, applied right before the next start
        fields.append(f)
    return {"supported": True, "note": g.get("note"), "fields": fields}


def _same_value(old, new: str) -> bool:
    """The value already in the file, written perhaps a little differently (8 vs "8", True vs true)."""
    def norm(v):
        t = str("" if v is None else v).strip().strip('"').strip()
        if t.lower() in ("true", "false"):
            return t.lower()
        if re.fullmatch(r"-?\d+(\.0+)?", t):
            return str(int(float(t)))
        return t
    return norm(old) == norm(new)


QUEUE_ID = "__essentials__"       # config_forms' waiting-changes store, for these quick fields


def save(mgr, server_id: str, values: dict, user: str = "system") -> dict:
    """Save the quick fields that changed. Every value is checked before anything is written;
    a field that can't be written doesn't stop the others (they're listed in "failed").
    For a running game that rewrites its settings file when it stops, the change waits
    and is applied right before the next start ("pending")."""
    srv = mgr.get_server(server_id)
    if not srv:
        raise ValueError("Server not found")
    key = game_key(srv)
    if not key:
        if not srv.get("clusterId") and any(str(k).startswith("auto[") for k in values):
            from core import auto_settings
            return auto_settings.save(mgr, server_id, values, user=user)
        raise ValueError("No quick settings for this server")
    g = GAMES[key]
    running = mgr.is_running(server_id)
    if not running and user != "queued":
        try:     # older waiting changes go in first, so they can't land on top of these at the next start
            from core import config_forms
            config_forms.flush_pending(mgr, server_id)
        except Exception as e:
            print(f"[WARN] waiting settings changes: {e}")
        srv = mgr.get_server(server_id) or srv
    srv = dict(srv)
    try:
        from core import config_forms
        waiting = dict(config_forms.pending(mgr, server_id).get(QUEUE_ID) or {}) if user != "queued" else {}
    except Exception:
        waiting = {}
    unqueue = []
    plan = []
    for fkey, label, typ, where in g["fields"]:
        if fkey not in values:
            continue
        value = values[fkey]
        value = "" if value is None else str(value).strip()
        t = typ if isinstance(typ, str) else "select"
        if t == "password" and value == "" and not values.get(fkey + "__clear"):
            continue   # blank password field = keep the current one
        if t == "select" and value == "":
            continue   # "(not set)" left as it is
        if t == "int":
            if not re.match(r"^\d{1,10}$", value):
                raise ValueError("%s must be a whole number" % label)
            if int(value) > 4294967295:          # room for map seeds like Rust's (up to 2147483647)
                raise ValueError("%s is too big" % label)
        if t == "select" and value not in [c[0] if isinstance(c, list) else c for c in typ]:
            raise ValueError("Pick a value for %s from the list" % label)
        if t == "bool":
            value = "true" if value.lower() in ("1", "true", "yes", "on") else "false"
        if where[0] == "ark_url" and re.search(r'[\s?&"]', value):
            raise ValueError("%s can't contain spaces, ? or & (ARK reads it from the launch line)" % label)
        if where[0] == "launch" and '"' in value:
            raise ValueError("%s can't contain quotes" % label)
        if any(ch in value for ch in "\r\n") or len(value) > 200:
            raise ValueError("%s is too long or has line breaks" % label)
        if key == "896660" and fkey == "password" and value and (
                len(value) < 5 or value.lower() in (values.get("name") or read_value(srv, ("launch", "-name", " ")) or "").lower()):
            raise ValueError("Valheim passwords need at least 5 characters and can't be part of the server name")
        try:
            current = read_value(srv, where)
        except Exception:
            current = None
        if fkey in waiting:
            if _same_value(waiting[fkey], value):
                continue   # already waiting with this value
            if _same_value(current, value):
                unqueue.append(fkey)   # set back to what the file has: drop the waiting change
                continue
        if _same_value(current, value):
            continue   # already like that (or empty and not set) - don't touch the file
        plan.append((fkey, label, t, where, value))

    saved, files, failed, pending, errors = [], set(), [], [], []
    later = {}
    for fkey, label, t, where, value in plan:
        if running and where[0] in ("ini", "ini_tuple", "ark_name"):
            from core.config_forms import rewritten_on_exit
            try:
                rewritten = rewritten_on_exit(_resolve(srv, where[1]))
            except Exception:
                rewritten = False
            if rewritten:      # the game would undo it when it stops: apply it before the next start
                later[fkey] = value
                pending.append(fkey)
                continue
        try:
            kind, out = write_value(srv, where, value, t)
        except Exception as e:
            srv.pop("_also_args", None)
            failed.append({"key": fkey, "label": label, "error": str(e)[:200]})
            errors.append(e)
            continue
        if "_also_args" in srv:
            srv["launchArgs"] = srv.pop("_also_args")
        if kind == "args":
            srv["launchArgs"] = out
        else:
            files.add(os.path.basename(out))
        saved.append(fkey)
    if (srv.get("launchArgs") or "") != (mgr.get_server(server_id).get("launchArgs") or ""):
        servers = mgr.load_servers()
        for s in servers:
            if s.get("id") == server_id:
                s["launchArgs"] = srv["launchArgs"]
        mgr.save_servers(servers)
        files.add("launch options")
    if unqueue:
        from core import config_forms
        config_forms._unqueue(mgr, server_id, QUEUE_ID, unqueue)
        saved += unqueue
    if later:
        from core import config_forms
        config_forms._queue(mgr, server_id, QUEUE_ID, later)
        mgr._audit("game_settings_queued", server_id, user=user, fields=sorted(later))
    if saved:
        mgr._audit("game_settings", server_id, user=user, fields=saved)
    if failed and not saved and not pending:
        if len({type(e) for e in errors}) == 1 and len(errors) == 1:
            raise errors[0]            # keep its kind (first-run settings wait on FileNotFoundError)
        if all(isinstance(e, FileNotFoundError) for e in errors):
            raise FileNotFoundError("; ".join("%s: %s" % (f["label"], f["error"]) for f in failed))
        raise ValueError("; ".join("%s: %s" % (f["label"], f["error"]) for f in failed))
    out = {"saved": saved + pending, "where": sorted(files), "restart_needed": running and bool(saved or pending),
           "failed": failed, "pending": pending}
    out["message"] = save_message(out)
    return out


def save_message(r: dict) -> str:
    """What happened, in one or two plain sentences (the desktop app and web panel both show it)."""
    parts = []
    written = [k for k in r.get("saved") or [] if k not in (r.get("pending") or [])]
    if written:
        parts.append("Saved to %s." % ", ".join(r.get("where") or ["the game's settings"]))
    if r.get("pending"):
        parts.append("The game rewrites its settings file when it stops, so %s will be applied right before "
                     "the next start." % ("this change" if len(r["pending"]) == 1 else "these changes"))
    if r.get("failed"):
        parts.append("Not saved: " + "; ".join("%s (%s)" % (f["label"], f["error"]) for f in r["failed"]))
    if not parts:
        return "Nothing changed."
    if r.get("restart_needed"):
        parts.append("Restart the server to use them.")
    return " ".join(parts)
