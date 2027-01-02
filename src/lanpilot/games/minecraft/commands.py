"""Reading the ``help`` of Minecraft servers, and texts for its commands.

The server names each command with its arguments, one after the other without anything between
them: ``/help [<command>]/kick <targets> [<reason>]/xp -> experience``. It has no descriptions, so
the ones of the original game's commands come with LANPilot.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import replace

from lanpilot.core.adapters import ConsoleCommand
from lanpilot.i18n import M

COMMAND = re.compile(r"/([A-Za-z0-9_.:-]{1,60})([^/]*)")
ALIAS = re.compile(r"^-> ([A-Za-z0-9_.:-]{1,60})$")
# Before 1.13 "help" had pages with a heading, and a tip at the end of the first one.
PAGE_TEXT = re.compile(r"--- Showing help page .*? ---|Tip: Use the <tab> key.*")
MAX_ARGUMENTS = 160  # "gamerule" lists all its rules twice, 3000 characters

TEXTS = {
    "about": M("Show the server's version"),
    "advancement": M("Give advancements to players or take them away"),
    "attribute": M("Show or change an attribute of a creature, such as its health"),
    "ban": M("Ban a player for good, by name"),
    "ban-ip": M("Ban an address for good"),
    "banlist": M("Show who is banned"),
    "bossbar": M("Show and change bars at the top of the screen"),
    "clear": M("Empty the inventory of players"),
    "clone": M("Copy blocks from one place to another"),
    "damage": M("Hurt a creature or a player"),
    "data": M("Show or change the data of blocks and creatures"),
    "datapack": M("List data packs, switch them on and off"),
    "debug": M("Record what the server spends its time on"),
    "defaultgamemode": M("Game mode for players who are new"),
    "deop": M("Take operator rights away from a player"),
    "difficulty": M("Show or set the difficulty"),
    "effect": M("Give effects to creatures and players, or end them"),
    "enchant": M("Enchant what a player holds"),
    "execute": M("Run a command as somebody else, somewhere else or under a condition"),
    "experience": M("Give experience to players or take it away"),
    "fill": M("Fill an area with a block"),
    "fillbiome": M("Change the biome of an area"),
    "forceload": M("Keep parts of the world loaded without players"),
    "function": M("Run a function from a data pack"),
    "gamemode": M("Set a player's game mode"),
    "gamerule": M("Show or set a rule of the game, such as keep_inventory"),
    "give": M("Give items to players"),
    "help": M("List the commands"),
    "item": M("Change items in inventories and chests"),
    "kick": M("Remove a player from the server"),
    "kill": M("Kill creatures or players"),
    "list": M("Show the players"),
    "locate": M("Find the nearest structure, biome or place of interest"),
    "loot": M("Hand out what a chest or a creature would drop"),
    "me": M("Tell everyone what you are doing"),
    "msg": M("Send a message to one player"),
    "mspt": M("Show how long the server needs for a tick"),
    "op": M("Give a player operator rights"),
    "pardon": M("Lift a player's ban"),
    "pardon-ip": M("Lift the ban of an address"),
    "particle": M("Show particles"),
    "pl": M("List the plugins"),
    "place": M("Place a structure or a feature of the landscape"),
    "playsound": M("Play a sound to players"),
    "plugins": M("List the plugins"),
    "random": M("Roll a random number"),
    "recipe": M("Unlock recipes for players or lock them"),
    "reload": M("Load data packs again; on Paper and Spigot better restart the server"),
    "ride": M("Put a creature on another one, or take it off"),
    "save-all": M("Save the world now"),
    "save-off": M("Stop saving the world automatically"),
    "save-on": M("Save the world automatically again"),
    "say": M("Write to everyone"),
    "schedule": M("Run a function later"),
    "scoreboard": M("Points and teams' scores"),
    "seed": M("Show the seed of the world"),
    "setblock": M("Change one block"),
    "setidletimeout": M("Remove players who do nothing for so many minutes; 0: never"),
    "setworldspawn": M("Where new players start"),
    "spawnpoint": M("Where a player comes back after dying"),
    "spectate": M("Let a spectator look through somebody's eyes"),
    "spreadplayers": M("Spread players over an area"),
    "stopsound": M("End a sound"),
    "summon": M("Create a creature"),
    "tag": M("Mark creatures and players"),
    "team": M("Create teams and put players into them"),
    "teammsg": M("Send a message to the own team"),
    "teleport": M("Move players or creatures to another place"),
    "tell": M("Send a message to one player"),
    "tellraw": M("Send a formatted message to players"),
    "tick": M("Show the load, or change the speed of the game"),
    "time": M("Show or set the time of day"),
    "title": M("Show a large text on the screen"),
    "tps": M("Show how many ticks per second the server manages; 20 is normal"),
    "transfer": M("Send players to another server"),
    "ver": M("Show the server's version"),
    "version": M("Show the server's version"),
    "weather": M("Set the weather"),
    "whitelist": M("Who may join while the whitelist is on"),
    "worldborder": M("Show or move the border of the world"),
}


def parse_help(answer: str) -> list[ConsoleCommand]:
    """The commands in an answer to ``help``. On Paper most stand there a second time with their
    namespace (``/minecraft:kick``); those are left out."""
    found = []
    for name, rest in COMMAND.findall(PAGE_TEXT.sub("", answer)):
        if ":" in name:
            continue
        # Old servers join two forms of a command: "/kill OR /kill <player>".
        arguments = " ".join(rest.split()).removesuffix("OR").rstrip()
        alias = ALIAS.match(arguments)
        if alias:
            found.append(ConsoleCommand(name, "", M("Same as {name}", name=alias[1])))
            continue
        if len(arguments) > MAX_ARGUMENTS:
            arguments = arguments[: MAX_ARGUMENTS - 1] + "…"
        found.append(ConsoleCommand(name, arguments))
    return found


def with_texts(commands: Iterable[ConsoleCommand]) -> list[ConsoleCommand]:
    return [
        item if item.description else replace(item, description=TEXTS.get(item.name, ""))
        for item in commands
    ]
