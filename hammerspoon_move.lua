-- hammerspoon_move.lua — Pro Tools folder moves + output assignment via
-- macOS Accessibility. The free port of the technique SoundFlow's public
-- script uses (SoundFlow itself is a separate paid native app; it does NOT
-- use Hammerspoon — but both work through the same macOS Accessibility
-- layer, and Hammerspoon exposes that layer for free).
--
-- NO MOUSE DRAG. The move is: select tracks (via PTSL, done by
-- move_via_ui.py), right-click a selected track's nameplate in the Edit
-- window, choose "Move to..." -> folder name. Outputs: click the Mix
-- window output selector and pick the bus BY NAME (e.g. "DRUMS BUS
-- (Stereo)") — no signal-path id needed.
--
-- SETUP (once, on the Mac):
--   brew install --cask hammerspoon
--   Open Hammerspoon and allow it in System Settings > Privacy & Security
--   > Accessibility. (The `hs` command-line tool must be on PATH.)
--   Load this file from ~/.hammerspoon/init.lua with:
--     dofile(os.getenv("HOME") .. "/Downloads/pro-tools-session-prep/hammerspoon_move.lua")
--
-- DIAGNOSE FIRST (before any move) — run in Terminal and paste the output:
--   hs -c 'dofile(os.getenv("HOME") .. "/Downloads/pro-tools-session-prep/hammerspoon_move.lua"); print(goode.diagnose())'
-- It prints exactly what Accessibility sees in your Edit/Mix windows, so
-- the selectors below can be tuned to your setup. The move/output
-- functions are written defensively and log what they found at each step,
-- but the AX tree of a 130-track session has never been dumped yet — the
-- diagnose output is what turns this from a best guess into a working
-- script.
--
-- Called by move_via_ui.py via `hs -c`, which dofiles this script and
-- calls goode.moveTracksToFolderJson(path) / goode.setOutputJson(path).

goode = {}

local function out(...)
    -- print() goes to the Hammerspoon console AND to `hs -c` stdout.
    print(...)
end

local function ptApp()
    local app = hs.application.get("Pro Tools")
    if not app then return nil, "Pro Tools is not running" end
    return app
end

local function axApp()
    local app, err = ptApp()
    if not app then return nil, err end
    local ax = hs.axuielement.applicationElement(app)
    if not ax then return nil, "could not get Pro Tools AX element" end
    return ax
end

-- Depth-first walk of an AX tree. fn(el, depth) returns true to stop.
local function walk(el, fn, depth)
    depth = depth or 0
    if not el then return false end
    if fn(el, depth) then return true end
    local ok, children = pcall(function()
        return el:attributeValue("AXChildren")
    end)
    if ok and children then
        for _, child in ipairs(children) do
            if walk(child, fn, depth + 1) then return true end
        end
    end
    return false
end

local function attr(el, name)
    local ok, v = pcall(function() return el:attributeValue(name) end)
    if ok then return v end
    return nil
end

local function titleOf(el)
    -- Pro Tools pads some titles with a trailing space
    -- (e.g. "Master - Master Track ") — trim, or exact matches fail.
    local t = attr(el, "AXTitle") or attr(el, "AXDescription") or ""
    return t:gsub("^%s+", ""):gsub("%s+$", "")
end

local function findWindow(ax, pattern)
    local wins = attr(ax, "AXWindows") or {}
    for _, w in ipairs(wins) do
        local t = titleOf(w)
        if t:find(pattern) then return w end
    end
    return nil
end

local function center(el)
    local pos = attr(el, "AXPosition")
    local size = attr(el, "AXSize")
    if not pos or not size then return nil end
    return { x = pos.x + size.w / 2, y = pos.y + size.h / 2 }
end

local function sleep(sec) hs.timer.usleep(sec * 1000000) end

-- Wait up to `timeout` seconds for fn() to return a non-nil value.
local function waitFor(fn, timeout)
    local deadline = hs.timer.secondsSinceEpoch() + (timeout or 5)
    while hs.timer.secondsSinceEpoch() < deadline do
        local v = fn()
        if v ~= nil then return v end
        sleep(0.2)
    end
    return nil
end

-- Find an open context/popup menu. Check the app's direct children
-- first, then each window's direct children — menus attach to one or
-- the other, and both checks are cheap (no tree walk).
-- (An earlier version did a recursive tree walk on every poll while
-- waiting, which in a 130-track session blew past the `hs -c` reply
-- timeout twice. Never walk the tree to find a menu.)
local function findOpenMenu(ax)
    local function scan(el)
        local ok, children = pcall(function()
            return el:attributeValue("AXChildren")
        end)
        if ok and children then
            for _, child in ipairs(children) do
                if attr(child, "AXRole") == "AXMenu" then return child end
            end
        end
        return nil
    end
    local m = scan(ax)
    if m then return m end
    local ok, wins = pcall(function()
        return ax:attributeValue("AXWindows")
    end)
    if ok and wins then
        for _, w in ipairs(wins) do
            m = scan(w)
            if m then return m end
        end
    end
    return nil
end

-- Open a track's context menu without needing mouse coordinates:
-- AXShowMenu on the element itself. Falls back to a synthesized
-- right-click at the element's center. Returns "axshowmenu",
-- "rightclick", or nil.
local function openContextMenu(el)
    local ok = pcall(function()
        el:performAction("AXShowMenu")
    end)
    if ok then
        sleep(0.6)
        return "axshowmenu"
    end
    local pt = center(el)
    if not pt then return nil end
    hs.eventtap.rightClick(pt)
    sleep(0.6)
    return "rightclick"
end

local function menuItems(menu)
    local items = {}
    walk(menu, function(el)
        if attr(el, "AXRole") == "AXMenuItem" then
            items[#items + 1] = el
        end
        return false
    end)
    return items
end

-- Normalise a menu title for matching: strip leading dashes/spaces that
-- Pro Tools uses to show nesting depth, and compare case-insensitively.
local function normMenuTitle(t)
    t = (t or ""):gsub("^[-–—%s]+", ""):gsub("%s+$", "")
    return t:lower()
end

local function clickElement(el)
    local ok = pcall(function() el:performAction("AXPress") end)
    if ok then return true end
    local pt = center(el)
    if pt then
        hs.eventtap.leftClick(pt)
        return true
    end
    return false
end

-- Find a track's group in a window. Track rows are AXGroups titled
-- "<name> - Audio Track" (per the Keyboard Maestro forum's working
-- AppleScript). Falls back to any element whose title starts with the
-- track name.
local function findTrackGroup(win, trackName)
    local found = nil
    local want = trackName:lower()
    -- Plain string compares only (track names can contain Lua pattern
    -- magic like "+" — never build a pattern from a track name).
    local function startsWith(s, prefix)
        return s:sub(1, #prefix) == prefix
    end
    walk(win, function(el)
        local role = attr(el, "AXRole")
        if role ~= "AXGroup" and role ~= "AXRow" then return false end
        local t = titleOf(el):lower()
        if t == want .. " - audio track" or t == want .. " - aux input"
            or t == want .. " - routing folder"
            or startsWith(t, want .. " -") then
            found = el
            return true
        end
        return false
    end)
    if found then return found end
    walk(win, function(el)
        local t = titleOf(el):lower()
        if startsWith(t, want) then
            found = el
            return true
        end
        return false
    end)
    return found
end

-- The element to right-click for a track's context menu: SoundFlow uses
-- the track's first popup button. Fall back to the static text carrying
-- the track name, then to the group itself.
local function rightClickTarget(group, trackName)
    local target = nil
    walk(group, function(el)
        if attr(el, "AXRole") == "AXPopUpButton" then
            target = el
            return true
        end
        return false
    end)
    if target then return target, "popup button" end
    walk(group, function(el)
        if attr(el, "AXRole") == "AXStaticText"
            and titleOf(el):lower():find(trackName:lower(), 1, true) then
            target = el
            return true
        end
        return false
    end)
    if target then return target, "name text" end
    return group, "group"
end

--- Move already-selected tracks into an existing folder.
--- trackNames: array of selected track names (first one is right-clicked).
--- folderName: exact routing-folder name, e.g. "KICKS".
function goode.moveTracksToFolder(trackNames, folderName)
    local ax, err = axApp()
    if not ax then return "ERROR: " .. err end
    local app = ptApp()
    app:activate()
    sleep(0.5)
    local win = findWindow(ax, "Edit:")
    if not win then
        return "ERROR: no Edit window found (title containing 'Edit:'). " ..
            "Open the Edit window in Pro Tools and retry."
    end
    pcall(function() win:performAction("AXRaise") end)
    sleep(0.3)
    local first = trackNames[1]
    local group = findTrackGroup(win, first)
    if not group then
        return "ERROR: could not find track group for '" .. first ..
            "' in the Edit window. Run goode.diagnose() and paste the output."
    end
    local target, how = rightClickTarget(group, first)
    -- Open the context menu via AXShowMenu (no coordinates needed);
    -- fall back to a synthesized right-click at the target's center.
    local method = openContextMenu(group)
    if not method then
        method = openContextMenu(target)
    end
    if not method then
        return "ERROR: could not open a context menu for '" .. first ..
            "' (tried AXShowMenu on the group and on its " .. how .. ")."
    end
    local menu = waitFor(function() return findOpenMenu(ax) end, 5)
    if not menu then
        return "ERROR: no context menu appeared after opening it for '" ..
            first .. "' (via " .. method .. ")."
    end
    -- Find "Move to..." and open its submenu.
    local moveItem = nil
    for _, item in ipairs(menuItems(menu)) do
        if normMenuTitle(titleOf(item)):find("^move to") then
            moveItem = item
            break
        end
    end
    if not moveItem then
        local titles = {}
        for _, item in ipairs(menuItems(menu)) do
            titles[#titles + 1] = titleOf(item)
        end
        return "ERROR: no 'Move to...' item in the context menu. Saw: " ..
            table.concat(titles, " | ")
    end
    -- Hover/click to expand the submenu, then find the folder entry.
    pcall(function() moveItem:performAction("AXPress") end)
    sleep(0.5)
    local want = normMenuTitle(folderName)
    local folderItem = nil
    for _, item in ipairs(menuItems(menu)) do
        if normMenuTitle(titleOf(item)) == want then
            folderItem = item
            break
        end
    end
    if not folderItem then
        return "ERROR: folder '" .. folderName ..
            "' not found under 'Move to...'. Run goode.diagnose() — nested " ..
            "folders may need their parent opened first."
    end
    clickElement(folderItem)
    sleep(0.5)
    return "OK: moved " .. #trackNames .. " track(s) to '" .. folderName .. "'"
end

--- Set the output of already-selected tracks by bus NAME.
--- busName: e.g. "DRUMS BUS". format: "Stereo" (default) — the menu entry
--- is usually "DRUMS BUS (Stereo)".
function goode.setOutput(trackNames, busName, format)
    format = format or "Stereo"
    local ax, err = axApp()
    if not ax then return "ERROR: " .. err end
    local app = ptApp()
    app:activate()
    sleep(0.5)
    local win = findWindow(ax, "Mix:")
    if not win then
        return "ERROR: no Mix window found (title containing 'Mix:'). " ..
            "Open the Mix window in Pro Tools and retry."
    end
    pcall(function() win:performAction("AXRaise") end)
    sleep(0.3)
    local first = trackNames[1]
    local strip = findTrackGroup(win, first)
    if not strip then
        return "ERROR: could not find channel strip for '" .. first ..
            "' in the Mix window. Run goode.diagnose() and paste the output."
    end
    -- The output selector is a popup button on the strip. Pick it by
    -- title ("Audio Output Path selector") — the diagnose dump proved
    -- the layout: input y=657, output y=675, automation y=708, so the
    -- output is the 2nd popup button, but the title match is robust
    -- across strip types (auxes have a different button set).
    local buttons = {}
    walk(strip, function(el)
        if attr(el, "AXRole") == "AXPopUpButton" then
            buttons[#buttons + 1] = el
        end
        return false
    end)
    if #buttons == 0 then
        return "ERROR: no popup buttons found on strip '" .. first ..
            "'. Is the Mix window showing I/O (View > Mix Window Views > I/O)?"
    end
    table.sort(buttons, function(a, b)
        local pa, pb = attr(a, "AXPosition"), attr(b, "AXPosition")
        return (pa and pa.y or 0) < (pb and pb.y or 0)
    end)
    local btn = nil
    for _, b in ipairs(buttons) do
        if titleOf(b):find("Output Path selector") then
            btn = b
            break
        end
    end
    btn = btn or buttons[2] or buttons[1]
    local btnTitle = titleOf(btn)
    pcall(function() btn:performAction("AXPress") end)
    local menu = waitFor(function() return findOpenMenu(ax) end, 5)
    if not menu then
        return "ERROR: no popup menu appeared for the output selector " ..
            "(button title was '" .. btnTitle .. "')."
    end
    local candidates = {
        busName .. " (" .. format .. ")",
        busName,
    }
    local function pickFrom(items)
        for _, cand in ipairs(candidates) do
            for _, item in ipairs(items) do
                if normMenuTitle(titleOf(item)) == normMenuTitle(cand) then
                    return item
                end
            end
        end
        return nil
    end
    local item = pickFrom(menuItems(menu))
    if not item then
        -- Maybe under a "track" submenu (SoundFlow's path is
        -- ['track', 'FolderName(Stereo)']).
        for _, mi in ipairs(menuItems(menu)) do
            if normMenuTitle(titleOf(mi)) == "track" then
                pcall(function() mi:performAction("AXPress") end)
                sleep(0.5)
                item = pickFrom(menuItems(menu))
                if item then break end
            end
        end
    end
    if not item then
        -- Type-select fallback: type the bus name, then Return.
        hs.eventtap.keyStrokes(busName)
        sleep(0.4)
        hs.eventtap.keyStroke({}, "return")
        sleep(0.5)
        return "OK (type-select fallback): set output to '" .. busName ..
            "' — VERIFY in the Mix window."
    end
    clickElement(item)
    sleep(0.5)
    return "OK: set output to '" .. busName .. "' for " .. #trackNames ..
        " track(s)"
end

--- Surgical probe for the open-menu question. Does ONLY: find the
--- first audio track, right-click its nameplate, wait 1s, then list
--- the app element's DIRECT children (role / title). No recursion, no
--- polling — it cannot time out. If a context menu opened, it shows
--- here (or its absence proves the click itself missed / no menu
--- opened, which is a different fix). Run via:
---   hs -c 'dofile(".../hammerspoon_move.lua"); print(goode.diagClick())'
function goode.diagClick()
    local lines = {}
    local function add(s) lines[#lines + 1] = s end
    local ax, err = axApp()
    if not ax then return "ERROR: " .. err end
    local app = ptApp()
    app:activate()
    sleep(0.5)
    hs.eventtap.keyStroke({}, "escape")
    sleep(0.3)
    local win = findWindow(ax, "Edit:")
    if not win then return "ERROR: no Edit window found." end
    pcall(function() win:performAction("AXRaise") end)
    sleep(0.3)
    local firstGroup = nil
    walk(win, function(el)
        if attr(el, "AXRole") == "AXGroup"
            and titleOf(el):find(" %- Audio Track") then
            firstGroup = el
            return true
        end
        return false
    end)
    if not firstGroup then
        return "ERROR: no 'Audio Track' group found in Edit window."
    end
    add("TRACK: " .. titleOf(firstGroup))
    local target, how = rightClickTarget(firstGroup, titleOf(firstGroup))
    local pt = center(target)
    if pt then
        add(string.format("TARGET: %s at x=%.0f y=%.0f", how, pt.x, pt.y))
    end
    local method = openContextMenu(firstGroup)
    if not method then method = openContextMenu(target) end
    add("OPENED MENU VIA: " .. (method or "FAILED"))
    sleep(0.5)
    local function listChildren(el, label)
        add(label)
        local ok, children = pcall(function()
            return el:attributeValue("AXChildren")
        end)
        if ok and children then
            for _, child in ipairs(children) do
                add("  [" .. (attr(child, "AXRole") or "?") .. "] " ..
                    titleOf(child))
            end
        else
            add("  (could not read children)")
        end
    end
    listChildren(ax, "APP DIRECT CHILDREN after opening menu:")
    listChildren(win, "EDIT WINDOW DIRECT CHILDREN after opening menu:")
    local menu = findOpenMenu(ax)
    if menu then
        add("MENU ITEMS:")
        for _, item in ipairs(menuItems(menu)) do
            add("  - " .. titleOf(item))
        end
    else
        add("NO AXMenu found under app or Edit window.")
    end
    hs.eventtap.keyStroke({}, "escape")
    return table.concat(lines, "\n")
end

--- Diagnose: dump what Accessibility actually sees, so the selectors
--- above can be tuned. Paste the whole output back to Muse.
function goode.diagnose()
    local lines = {}
    local function add(s) lines[#lines + 1] = s end
    local ax, err = axApp()
    if not ax then return "ERROR: " .. err end
    local app = ptApp()
    app:activate()
    sleep(0.5)
    -- Dismiss any menu left open by a previous run.
    hs.eventtap.keyStroke({}, "escape")
    sleep(0.3)
    local wins = attr(ax, "AXWindows") or {}
    add("WINDOWS:")
    for _, w in ipairs(wins) do
        add("  [" .. (attr(w, "AXRole") or "?") .. "] " .. titleOf(w))
    end
    local edit = findWindow(ax, "Edit:")
    if not edit then
        add("No Edit window found.")
        return table.concat(lines, "\n")
    end
    add("\nEDIT WINDOW — track groups (role / title), up to 15:")
    local n = 0
    walk(edit, function(el)
        local role = attr(el, "AXRole")
        if role == "AXGroup" or role == "AXRow" then
            local t = titleOf(el)
            -- Track rows look like "KICK - Audio Track"; skip the
            -- toolbar clusters ("Edit Mode Cluster", ...).
            if t:find(" %- ") then
                n = n + 1
                if n <= 15 then add("  [" .. role .. "] " .. t) end
                if n == 15 then return true end
            end
        end
        return false
    end)
    if n == 0 then add("  (none found)") end
    -- Children of the first audio track group: what can we right-click?
    local firstGroup = nil
    walk(edit, function(el)
        if attr(el, "AXRole") == "AXGroup"
            and titleOf(el):find(" %- Audio Track$") then
            firstGroup = el
            return true
        end
        return false
    end)
    if firstGroup then
        add("\nFIRST AUDIO TRACK GROUP: " .. titleOf(firstGroup))
        add("Children (role / title):")
        for _, ch in ipairs(attr(firstGroup, "AXChildren") or {}) do
            add("  [" .. (attr(ch, "AXRole") or "?") .. "] " .. titleOf(ch))
        end
        local target, how = rightClickTarget(firstGroup, titleOf(firstGroup))
        add("Right-click target would be: " .. how)
        local pt = center(target)
        if pt then
            add(string.format("Target point: x=%.0f y=%.0f", pt.x, pt.y))
        end
        local method = openContextMenu(firstGroup)
        if not method then method = openContextMenu(target) end
        add("Menu opened via: " .. (method or "FAILED"))
        if method then
            local menu = waitFor(function() return findOpenMenu(ax) end, 3)
            if menu then
                add("\nCONTEXT MENU items:")
                for _, item in ipairs(menuItems(menu)) do
                    add("  - " .. titleOf(item))
                end
                for _, item in ipairs(menuItems(menu)) do
                    if normMenuTitle(titleOf(item)):find("^move to") then
                        pcall(function() item:performAction("AXPress") end)
                        sleep(0.5)
                        add("\n'MOVE TO...' SUBMENU items:")
                        for _, sub in ipairs(menuItems(menu)) do
                            add("  - " .. titleOf(sub))
                        end
                        break
                    end
                end
                hs.eventtap.keyStroke({}, "escape")
            else
                add("\nNo context menu appeared on right-click.")
            end
        end
    else
        add("\nNo 'Audio Track' group found in Edit window.")
    end
    -- Mix window output selector for the same track.
    local mix = findWindow(ax, "Mix:")
    if mix and firstGroup then
        local name = titleOf(firstGroup):gsub(" %- Audio Track$", "")
        local strip = findTrackGroup(mix, name)
        if strip then
            add("\nMIX STRIP for '" .. name .. "': " .. titleOf(strip))
            walk(strip, function(el)
                if attr(el, "AXRole") == "AXPopUpButton" then
                    local pos = attr(el, "AXPosition") or {}
                    add("  [AXPopUpButton] '" .. titleOf(el) .. "' y=" ..
                        tostring(pos.y))
                end
                return false
            end)
        else
            add("\nNo Mix strip found for '" .. name .. "'.")
        end
    end
    return table.concat(lines, "\n")
end

-- JSON entry points for move_via_ui.py (args in a file, to dodge quoting).
function goode.moveTracksToFolderJson(path)
    local data = hs.json.decode(io.open(path):read("*a"))
    return goode.moveTracksToFolder(data.tracks, data.folder)
end

function goode.setOutputJson(path)
    local data = hs.json.decode(io.open(path):read("*a"))
    return goode.setOutput(data.tracks, data.bus, data.format)
end

return goode
