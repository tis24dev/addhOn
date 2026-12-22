# Changelog

All notable changes to addhOn, newest first. Versions follow the `vX.Y.Z` release tags.

The entries below are the published release notes for each version; the authoritative
per-release page, with the full commit list and the compare diff, is on
[GitHub Releases](https://github.com/tis24dev/addhOn/releases). Versions released before
the notes were generated automatically carry a link to their diff instead of a summary.

## [Unreleased]

## [5.32.0] - 2026-12-22

**Changes**

- **Washer phase 29 counts as the rotation after the cycle** (hOn app 2.33.5), like
  phase 20: "Keep Fresh" turns on, the program select keeps the program of the cycle,
  and the care events fire. The Pause switch is unchanged.
- **The "Energy saving", "Light" and "Half degree" switches are gone from air
  conditioners that fix them off**: each is removed from Home Assistant only where the
  appliance's command list leaves no way to turn it on. An automation or a dashboard
  card that uses one of them has to be updated.
- **A live-update topic the cloud refuses is retried**: the refusal was read as a
  subscription, so that appliance stayed without live updates, with "Subscribed" in the
  log. It is now asked again, up to three times per connection as the hOn app does,
  then logged once as a warning and left until the next connection; polling is
  unchanged.
- **No temperature is sent to a heat-pump water heater set to Fahrenheit**: on the M7,
  M8, M17 and M18 series with the panel in Fahrenheit, a new target is refused with a
  message. The new hOn app works in Fahrenheit there; this is a precaution, not yet
  seen on a real appliance. Power, mode changes and readings are unchanged.
- **M17 and M18 heat-pump water heaters in Eco show an unknown state** (hOn app
  2.33.5): they follow a weekly programme of their own that is not supported yet, so
  the state sensor no longer reads "Working" there, and the eco window sensor is
  unknown. Their controls are unchanged.
- **Vertical louvre positions "1" and "3" now have a name** (hOn app 2.33.5): they are
  shown as "Ceiling" and "Carpet", 9 as "Surround" and position 5 as "Boost". Only the
  text changes: automations and scenes keep working with the same values.
- **Cycle phases follow app 2.33.5**: a tumble dryer in phase 14 or 15 now reads
  "Drying" instead of "Heating", so an automation that waits for "Heating" no longer
  sees those two. A washer or washer-dryer in phase 29 now reads "Rotation
  start", and an HQD model in phase 30 reads "Weighing", instead of unknown.
- **A washer-dryer start with a drying time no longer sends the dry level "0"** where
  the model is not on the HQD platform: the current hOn app leaves the level out of such
  a start. It is a rare case, reached with a programme or a saved favourite that holds
  both values. HQD washer-dryers are unchanged.
- **Keep Fresh and washer-dryer options count in a programme's duration as in the hOn
  app**: Keep Fresh adds no minutes, the options a model writes as numbered slots are
  now taken into account, and a wash-only washer-dryer cycle counts no drying.
- **Programme durations on HQD washers and dryers follow the current hOn app**: Haier
  corrected how the app works a duration out of the model's formulas, and addhOn had
  copied the old way. On a Candy BP 49SBL8-FR a cycle estimated at 1 minute in the cycle
  log now comes out at about half an hour or more. The same figure is used for the delayed
  start of washers that count it to the end of the cycle and for the minutes sent with
  a drying start: nothing changes there for the Haier models we have data for.
- **Air-to-water heat pumps (type AW) have read-only sensors** (#158): the water and
  target temperature of zone 1 and of the domestic hot water, the outdoor temperature,
  the selected mode, what the unit is doing and its error code, plus whether it is on
  and whether fast hot water, sterilization, eco, turbo, quiet and vacation mode are
  active. The temperature of zone 1 is the one of its water, not of the room. A water
  temperature of -30 °C or below shows as unknown for now, because what that value means
  is not known yet. Two more sensors, "Electric heater 1" and "2", come disabled: their
  meaning is guessed from the name. There are no controls, no zone 2 and no energy yet.
- **The diagnostics file lists the attributes the account's appliance list gives each
  appliance**, for every type: a new `appliance_attributes` section with all the names.
  A value is shown only for keys known to be a version, a type or a heat pump's setup;
  any other key, an account id included, gives just the type and length of its value.
- **A MAC address written without separators no longer shows in the diagnostics file**: in
  the attributes, the command history and the statistics of every type, one such as
  `aabbccddeeff` is now hidden like one with ":" or "-", also when it is made of digits
  alone and the file would print it as a number. An error register, which is made of the
  same digits and can be as long, is left as it is.
- **The diagnostics file of an air-to-water heat pump carries what the hOn app reads
  about it** (#158): the attributes that say how zones and hot water are connected, the
  energy statistics with the date the cloud last stored them, the error log, the
  schedules and the zone configuration. The five
  requests go out only while the file is being made and only for this type, once each: a
  refused one is written down with its status and never starts a new sign-in. The names
  of rooms, zones and schedules, account ids and the MAC address are not shown. The file
  also carries the command catalog as the cloud sent it, with the rules of every
  program, and the reported values whose text the file would otherwise change (an error
  code `00` shown as 0).

## [5.31.0] - 2026-12-20

**Changes**

- **Power on, power off and mode changes keep the air conditioner's settings**: on an
  air conditioner driven by programmes, these commands went out with the factory
  defaults, so the vertical louvre went back to position 5, the target temperature
  to 22 °C and the fan to auto (#160). Power off now sends only the power state and
  the "Key beep" setting, as the hOn app does. Power on, a mode change and the ECO
  mode switch now keep the louvres, temperature, fan and other settings the unit has;
  ECO mode still applies its own values on top, and turning it off gives the
  temperature, fan and louvres back to the programme's values, as the hOn app does.
  Power on now resumes the last mode instead of starting in auto.
- **Air conditioner commands sent close together wait for each other**: a temperature,
  fan, louvre or switch change sent while a power on was still waiting for its answer
  could turn the unit off again, and one sent right after a power off could turn it back
  on. ECO mode turned on during a mode change or a power off undid it, and turned off just
  after being turned on left its louvre positions on the unit and ECO mode in the next
  starts. Each command now waits for the previous one to be answered and carries the
  settings that one left; ECO mode asked while the unit is being turned off is refused,
  as it already is at a unit that is off. Fridge program starts wait for each other too.
- **A null value from the cloud no longer fails a read or a command**: one parameter
  sent as null could make every read of that appliance fail. Its entity now shows as
  unknown until a value comes, and the others are read as usual.
- **"Key beep" off also silences mode changes and power on and off**: on an air
  conditioner driven by programmes, a mode change, a power on or off and the ECO mode
  switch went out with the unit's own beep setting, so the unit beeped even with
  "Key beep" off (#152). They now carry the setting chosen in Home Assistant; nothing
  changes where the switch was never used.
- **A scene that sets "Key beep" and the mode together keeps the beep it chose**: the
  start or stop read the beep setting when Home Assistant asked for it, so a "Key beep"
  change sent in the same moment could be undone by it. It is now read right before
  the command goes out.
- **The air-conditioner "Key beep" switch now reads as its name says**: on means the
  unit beeps on each command, off means it stays silent (#152, checked on the unit by
  the reporter). It worked the other way round, as the old "Eco" switch did. The entity
  ID does not change, so an automation that turned "Eco" on to silence the unit must
  now turn "Key beep" off.
- **The "Key beep" setting survives a Home Assistant restart**: the unit never reports
  it, so after a restart the switch showed the beep on and the next temperature or switch
  change turned it back on. The value last set from Home Assistant is now kept and sent
  again; a unit whose beep was never set from Home Assistant still shows it on.
- **A settings switch with a value other than 0 or 1 reads as unknown**: the air
  conditioner, wine cellar and cooker hood switches showed such a value as off, which
  the inverted "Key beep" switch would have shown as on.
- **A wine cellar setpoint keeps the preset the zone shows**: with a preset sent from
  Home Assistant still running on a zone (for example Whisky, which shares its program
  code with Red), a new temperature that the preset accepts now goes out with that
  preset, as the hOn app does, instead of with the standard program of the same code.
- **The read after a command always reads**: the context read that follows a command
  no longer skips itself when the appliance had been read in the 5 seconds before,
  since that read was from before the command and showed the state it changed.
- **A failed context read no longer passes for a fresh one**: an update whose read
  failed used to mark the appliance as read, so a new read in the next 5 seconds was
  skipped; only a read that succeeds marks it now.
- **Wine cellar program per zone**: a cellar whose catalogue has programs gets one
  program select per zone, with the standard programs and the presets, named as in
  the hOn app. Choosing one starts it on that zone at its default temperature (a
  preset's own temperature). The state is the last program Home Assistant sent to the
  zone while the zone keeps that program's code, as the app shows it; a program changed
  from the panel or the app shows as the standard program of the code the zone reports.
- **Wine cellar zone temperatures are set as the hOn app sets them**: a zone target
  went out through the cellar's settings, which the cloud accepts while the cellar
  refuses any temperature outside the programme it runs, so Home Assistant showed a
  temperature the cellar was not keeping (discussion #62). A zone temperature now
  starts a programme for that zone, as the app does: the running one when it accepts
  the temperature, otherwise the first standard programme (red, white, sparkling)
  that does. A temperature no programme of the zone accepts is refused with a message
  and nothing is sent. A cellar whose catalogue has no programmes keeps the old write.
- **Wine cellar temperatures in whole degrees**: the zone target temperatures showed
  the tenths the cellar reports (7.8 for 8, 16.1 for 16) and stepped by 0.1. They now
  read rounded to the whole degree, step by 1 and send whole degrees, as the hOn app
  does. An automation that sets a fraction sends it rounded.
- **The wine cellar light sends only the light**: switching the light on or off also
  sent both zone target temperatures, read back from the cellar, which can hold a value
  the cellar had refused (discussion #62). The light now sends `lightStatus` alone, as
  the hOn app does.
- **The air conditioner follows the HVAC mode given with a temperature**: an
  automation calling `climate.set_temperature` with an `hvac_mode` had the mode
  dropped, so a unit that was off stayed off and a unit in another mode stayed in it.
  The mode is now checked against the modes the unit offers and applied with the
  setpoint in a single command. The mode the unit already runs sends the temperature
  alone, so HomeKit, which sends the mode and then the temperature with that mode
  again, does not start the mode twice. With `off`, the setpoint is written first and
  a unit that is on is then turned off. With `fan_only` the temperature is ignored, as
  in the hOn app, and only the mode is applied. A temperature without a mode still
  leaves a unit that is off as it is.
- **An appliance removed from the hOn account is no longer polled**: it kept costing
  requests every minute, with a "Partial update" warning in the log each time. Once
  the account's appliance list confirms it is gone (two reads in a row, six hours
  apart), it is no longer read, its entities show as unavailable, and one warning says
  so. A reload, or the appliance coming back to the account, ends it.
- **The changed-appliances notice reloads the integration for you**: the Repairs notice
  raised when appliances are added to, removed from or updated on the hOn account only
  told you to find the Reload menu. It can now be fixed from the Repairs page: one
  confirmation and the integration reloads.
- **A start that fails after renewing the sign-in keeps the renewed sign-in**: the
  renewed hOn token was saved only after a successful start or update, so a start that
  renewed it and then failed (cloud down, appliance list unavailable) lost it, and the
  next attempt could need a full sign-in, with a new 2FA code on accounts that use it.
  It is now saved on a failed start too, when it changed.
- **A command reads back only the appliance it went to**: after every command the
  integration refreshed every appliance of the account, three requests each. It now
  reads again the state of the commanded appliance alone (each zone of a multi-zone
  appliance) and shows it at once. When that read fails, the full refresh runs as
  before and a failure is reported on the command as before.
- **One request less per appliance at start**: the first update after the start read
  again the state the start had read seconds before. It now uses that state when it is
  under a minute old.
- **Statistics and cleaning counters read every 10 minutes instead of every minute**:
  each appliance cost three requests a minute to the hOn cloud, two of them for
  counters that move only when a cycle ends. They are now read at most every 10
  minutes, and once more right after a washer, washer-dryer, dryer or dishwasher
  cycle ends; the first update after the start still reads them. An update that finds
  the appliance read seconds earlier (after a command, at a cycle's start or end) no
  longer reads them either. The programme counter, the load percentage and the drum
  and filter cleaning binary sensors can now be up to 10 minutes late.
- **A program start is refused while remote control is off on the appliance**: on a
  washer, washer-dryer, dryer or dishwasher whose panel reports remote control off
  (`remoteCtrValid` at 0), the Start program button now stops with a translated message
  instead of sending a start, as the hOn app disables its start button. Nothing is
  sent, and the chosen program and options are kept for the next Start. An appliance
  that does not report the flag starts as before; options, pause and stop are never
  blocked.
- **No first-poll tolerance for an appliance still without its commands**: when a
  rate limit stopped the first poll before an appliance whose commands the setup
  could not load, that appliance was kept without its command entities. The first
  refresh now fails and Home Assistant retries the setup.
- **A connection error during the new sign-in keeps its real cause**: with an empty
  password every error was reported as a generic transport error.
- **No second 2FA code on the new sign-in**: entering the code step sent another code
  right after the sign-in that had already sent one. The step now waits for the code
  already on its way, and a new one goes out only when you ask for it, held back only
  while the account is rate limited.
- **The ECO mode switch sees Eco turned on from the hOn app**: an Eco start sent from
  the app or another phone after Home Assistant started was not seen until a reload, so
  the switch stayed off. It now reads the last start the cloud reports at every
  update, with no extra request.
- **The error explanation follows a change of language and survives a failed request**:
  the help text of an active error was asked for once per error code, so it stayed
  missing after Home Assistant changed language, or after a request that failed. It is
  now asked again in the new language, and a failed request is retried once at the
  next update. An answer without text is not asked again.
- **An appliance whose controls could not be loaded at start still retries the setup**:
  the first update keeps an appliance that fails it for a passing reason, with what the
  setup had read. On an appliance whose controls had failed to load at setup and failed
  again on that first update, this kept it without its controls until a reload. Such
  an appliance now makes the setup retry, as before, until its controls load.
- **A cycle event no longer fires early, or twice, when the reading flickers**: if the
  washer's state changed and came back within the 10 seconds an event waits, the first
  wait still fired, after less than 10 seconds on that state, and the second fired the
  same event again. A new reading now cancels the waits of the previous one, so the
  event fires once, after a full 10 seconds.
- **The appliances notice also watches an account set up with no appliances**: on an
  account that had none when Home Assistant started, the six-hourly check never ran, so
  the first appliance added to it never raised the notice in Repairs. It now does.
- **Asking for a new two-step code respects the sign-in pause**: with the app's current
  sign-in, a new code is a new sign-in with the password, yet it went out even while the
  cloud was rate-limiting the account. It now waits like every other sign-in: refused
  while the account is held back, it lengthens the pause if the cloud refuses it again,
  and a request right after the first sign-in waits the few seconds left between two
  sign-ins.
- **A refused request no longer asks to re-authenticate when the session was just
  renewed**: with the app's current sign-in, a request refused with the tokens of a
  moment before, while another request was renewing the session, asked for a
  re-authentication. It now retries with the renewed session, and asks only when the
  session in use is the one refused.
- **A renewal answer with malformed tokens keeps the working session**: with the app's
  current sign-in, a renewal answer whose tokens were not text was taken as a success
  and its values sent as the session, so the next requests were refused. It is now an
  unreadable answer: the tokens held are kept and the renewal is tried again later.
- **A sign-in answer the cloud garbles is retried, not taken for a wrong password**:
  with the app's current sign-in, an answer that is not the expected data (a web page
  instead of the sign-in reply, for instance) was read as a refused password and asked
  for a re-authentication. It is now an unreadable answer, and the next update tries
  again.
- **The air-conditioner switch named "Eco" is now "Key beep"**: it never controlled an
  eco mode: it switches the beep the unit makes on each command (#152). The real ECO mode
  of the hOn app is the new "ECO mode" switch. The entity ID does not change; its
  on and off are swapped, see the "Key beep" entry above.
- **The error sensor carries the app's explanation of the error**: when a washer,
  washer-dryer or dryer reports a new error, addhOn asks the hOn cloud for the same help
  the app shows, and puts its title and steps in the `title` and `steps` attributes of
  the error sensor, in the language Home Assistant is set to. It is asked once per error
  code, in the background, so the regular updates never wait for it. If the cloud has no
  text, the sensor simply shows the code.
- **The error sensor of washers, washer-dryers and dryers shows the code the app
  shows**: the appliance reports its faults as a set of bits, and the app turns that into
  an error code. The sensor showed the raw value instead, so a fault could read as a
  number the app never displays. It now shows the same code as the app, and its new
  `codes` attribute lists every fault when more than one is active. "No error" ('0' or
  '00') reads as before. The Laundry Centre keeps its raw values.
- **New ECO mode switch for air conditioners, as the official app does it**: on units
  whose programmes offer Eco, a new switch restarts the running mode with Eco on or off,
  the way the app's programme screen sends it. Turning it on also sets what the app sets
  with it: the temperature and louvres the programme's own eco rule fixes (26 °C in
  cooling and 20 °C in heating on the units seen so far), the programme's first fan
  speed, and Rapid, Silent and Mute off. Turning it off restarts the mode with its own default temperature. The
  unit does not report Eco, so the switch shows it on, as the app does, while the last
  start sent it and the temperature, fan and louvres still match the rule: changing one
  of them shows it off. The switch is available only while the unit is on, so it never
  switches the unit on. The existing Eco switch (`echoStatus`) is unchanged.
- **Download Diagnostics notes option slots the cloud pushed untranslated**: when a
  realtime update names a numbered option slot (`opt1` to `opt9`) that the appliance's
  option map gives a real name, the diagnostics file now lists the slot, that name and
  when it arrived, so a maintainer can see it. Nothing changes in Home Assistant: the
  value is not renamed or translated, as in the official app.
- **New "Water tank full" problem sensor for tumble dryers**: on a dryer whose status
  reports the `message` field, a binary sensor turns on when the cloud signals that the
  condensed-water tank is full, the same signal the official app uses for its "water tank
  full" popup. Washers and washer-dryers do not get it, since the same field means
  something else there.
- **The replacement login token is also taken from inside the appliance list**: besides
  the top of an answer, the hOn cloud can put the replacement for the short-lived login
  token inside one of the answer's sections, as it does in the appliance list. addhOn
  now picks it up there too and switches to it at once.
- **A rule written for a setting as a plain value no longer stops the commands from
  loading**: a rule in the cloud's command list whose entry for a setting is not written
  as a table made the whole list fail to load, and the appliance came up without its
  controls. That entry alone is now skipped, and the other rules keep working.
- **Washers and washer-dryers show the programme's suggested detergent dose**: two new
  sensors, disabled by default, report the liquid and the powder detergent dose the
  programme catalogue suggests for the programme under way, or the one selected when none
  is under way, in quarters of a dose (the official app shows them as 2/4, for example).
  They appear on machines whose catalogue declares them.
- **Dishwashers show the programme's eco index, water efficiency and water saving**: three
  new sensors, disabled by default, report the ratings the programme catalogue gives the
  programme under way, or the one selected when none is under way: the eco index, the
  water efficiency rating and the water saving against washing by hand, in percent. They
  appear on dishwashers whose catalogue declares them.
- **Dishwashers show whether dishes can still be added**: a new binary sensor reports
  whether dishes can still be added to the running cycle, as the official app shows it.
  It appears only on dishwashers that report it.
- **Ovens show the meat probe's target temperature and whether the probe is connected**:
  a new sensor reports the temperature probe 1 is set to reach, and a new binary sensor
  reports whether probe 1 is connected, as the official app reads it. Each one appears
  only on ovens that report it.
- **A malformed rule no longer stops an appliance's commands from loading**: a rule in the
  cloud's command list whose trigger is not written as a table made the whole list fail
  to load, and the appliance came up without its controls. That rule alone is now
  skipped, and the others keep working.
- **The login token the cloud hands back with an answer is used, as the official app
  does**: the hOn cloud can return a replacement for the short-lived login token inside
  an ordinary answer. The app switches to it at once; addhOn ignored it and kept sending
  the old one until its own renewal. addhOn now switches to it too, with either sign-in,
  and renews the token when the replacement is about to expire.
- **Resuming a paused washer or washer-dryer sends `restartGN` only after a night wash,
  as the official app does**: the app resumes with `pause` alone, and adds `restartGN`
  only when the night wash is on. addhOn sent `restartGN` on every resume of the models
  whose schema has it. On a Hoover washer a resume carrying it did not restart the
  programme, and one with `pause` alone did. Models without `restartGN` are unchanged.
- **Every device of a multi-zone appliance follows its realtime updates**: the zone devices
  of one appliance share its update channel, and only the first one created took each
  update, so the others, the main device among them, changed only at the next poll (up to
  a minute later). Every device of the appliance now takes each update.
- **Realtime updates come back right after the cloud refuses the login token**: when the
  realtime channel refused the token as unauthorized, addhOn kept reconnecting with the
  same token for about 15 seconds, and then rebuilt the connection still with it unless
  the token was due to expire. It now refreshes the token and rebuilds the connection at
  the next check (within 5 seconds), and backs off if the refresh fails.
- **Favourites saved in the hOn app keep their settings**: a favourite stores its values
  inside the saved command, and addhOn read them only beside it, so a favourite programme
  started with the programme's defaults. Both places are read now.
- **A notice in Repairs when the appliances of the account change**: an appliance added
  to or removed from the hOn account, or one that got a new firmware or series, showed
  up only after a restart. addhOn now checks the appliance list every 6 hours and, when
  the same change is seen twice in a row, raises a notice in Settings > Repairs asking
  to reload the integration. The notice clears itself after the reload, or if the list
  goes back to how it was.
- **Sessions are renewed before the cloud refuses them**: the hOn session carries two
  tokens, and addhOn renewed it only on the longer-lived one (8 hours), while the other
  ends after 4 hours (15 minutes with the app's new sign-in). For the last hours of
  every session each request was first refused, then repeated after a renewal. The
  renewal now follows whichever token ends first.
- **One slow appliance no longer stops the whole integration from starting**: if an
  appliance could not be refreshed right after setup because of a network problem, a
  rate limit or a server error, the whole integration failed to start and Home
  Assistant retried it. That appliance now starts with the state read moments earlier
  during setup, and the next update refreshes it.
- **Fewer sign-ins with the password, and none while the cloud is rate-limiting**:
  addhOn signed in again with the password as soon as a token refresh failed, even
  when the refresh had only been turned away by a rate limit or a server error, and
  nothing kept two sign-ins apart. Such a refresh now just waits for the next try;
  two sign-ins of the same account are at least 15 seconds apart; after a sign-in
  refused for too many requests the next one waits 1 minute, then 2, 4, 8 and up to 15,
  until one succeeds. A poll that meets a rate limit stops there instead of retrying
  three times per appliance.
- **Cycle events for washers and washer-dryers**: a new "Cycle" event entity fires
  "Program finished" (with whether a care phase follows), "Care phase started",
  "Care phase finished" (anti-crease or Keep Fresh) and "Cycle ended", for use in
  automations. Each event fires only once the appliance has held that state for 10
  seconds, and none fires from the state found when Home Assistant starts. The event
  carries the programme, the phase and, when Home Assistant saw the cycle start, its
  duration in minutes.
- **New setups and re-authentications sign in the way the hOn app does today**: the
  official app no longer signs in the way addhOn has so far. A new setup, and any
  re-authentication, now uses the app's current sign-in; tested live, appliances,
  realtime updates and session renewal work the same. Existing setups keep the previous
  sign-in until they need to re-authenticate, so nothing changes for them now. If a new
  setup or a re-authentication fails, please report it with the error code shown.
- **Haier washer-dryers (HQD platform) dry when started with a dry level**: the start
  carried the programme's default "dry programme" flag, off, whenever no drying time went
  with the level, and on such a machine that start washed only. The flag now follows the
  drying as the app's Haier screen sends it: on with a dry level or a drying time, off
  without. Candy and Hoover washer-dryers, whose programmes have no such flag, are
  unchanged. If a Haier washer-dryer started from Home Assistant still washes only, or
  dries when it should not, please report it with the diagnostics file.
- **Air-conditioner Rapid, Silent and Night switches work together as in the hOn app**:
  turning Rapid on now turns Night off, turning Night on turns Rapid and the display
  off, turning Night off turns the display back on, and turning Silent on turns Rapid
  off. Rapid already turned Silent off by itself on the unit, so that is left to it.
  The fan speed is never changed.
- **Two air-conditioner switches take the names the hOn app gives them**: `muteStatus`,
  shown as "Mute", is the app's "Silent mode", and `silentSleepStatus`, shown as "Sleep
  mode", is the app's "Night mode". The names follow the app's own texts in every
  language; the entities and their IDs are unchanged.
- **Washer-dryer and air-conditioner program starts carry the programme's rules, as the
  official app's do** (#150): the app sends the programme's `programRules` back in every
  washer-dryer and air-conditioner start, and addhOn left them out. They now ride those
  starts unchanged. On a live air conditioner the cloud did not apply a rule sent this
  way: a start with Eco on and 23 °C stayed at 23 °C, although the rule sets 26 °C. Every
  other appliance type, and every other command, still sends no rules. If a washer-dryer
  programme with drying starts wash-only, please report it with the diagnostics file.
- **The air conditioner's Eco switch (`echoStatus`) keeps the value set from Home
  Assistant** (#152): the cloud never updates this parameter after a change (on a live
  unit, a delivered command left it at the value it had in February 2025), and every
  temperature, fan or switch change sends the whole settings group, so the next command
  put the old value back and the switch flipped back after a refresh. The value written
  from Home Assistant is now what the switch shows and what every later settings command
  carries, including power and mode changes on units driven through the settings
  command. After a restart it starts again from the default (off). On units whose power
  and mode go through a program start or stop, turning the unit on, off or changing its
  mode still sends the default, as the official app does. The switch keeps its name,
  polarity and entity id.
- **The Virtual Wine Cellar is recognised and named in the diagnostics file** (#149): the
  hOn app's Virtual Wine Cellar is a bottle inventory with no appliance behind it, which
  the cloud lists without a MAC address. It still creates no entities, but it is no longer
  dropped silently: the log says it was found, and the diagnostics file counts it as
  `virtual_wine_cellar` and shows its model, series and field names under
  `unconnected_appliances`. Downloading the diagnostics also reads its bottle inventory
  once, read-only, and records only the shape of the answer (the field names the hOn app
  reads, types, counts and the quantity, price and zone of the first bottle), never the
  names of the wines; any other key is counted, not written, and an answer refused by the
  cloud reads `http_error`. Fridges and freezers listed without a MAC address are counted
  the same way, as `inventory_only`.
- **Washer-dryers can start a wash-only cycle from Home Assistant** (#150): the dry level
  select of a washer-dryer now offers "No drying" wherever the programme lists it (Eco
  40-60, for example). It starts the programme without drying, with `dryLevel` "0" and
  `dryTime` "0", as the official app does from its wash tab. Picking a dry level again
  takes the drying back. During a wash-only cycle the select now reads "No drying"
  instead of unknown. Washing machines and tumble dryers are unchanged.
- **Note: on the Haier HQD washers the door stays locked after a Pause or a Stop from
  Home Assistant during the end-of-cycle tumbling** (#138): in the tumbling that ends a
  cycle (Keep Fresh or anti-crease) the firmware unlocks the door only on a key press on
  the panel (Start/Pause, or switching the machine off and on again). The official app has
  no unlock command either. A Pause from Home Assistant stops the tumbling, a Stop closes
  the cycle.
- **The cycle timeline judges a pause, resume or stop by the push that follows** (#138):
  the cloud empties the command slot of the appliance's context right after these
  commands, so they stayed `accepted` in the diagnostics file even when the machine obeyed
  in a few seconds. A push that shows the effect within 60 seconds of the send (`pause`
  to 1, `pause` to 0, the cycle closing) now marks the command `executed`, with
  `by: push`; a start is still judged by the slot only. One push confirms one command,
  the oldest waiting; a push stamped more than 5 seconds before the send is not its
  evidence; a push that arrives before the cloud has answered the send still counts.
- **The washer pause switch reads on while the end-of-cycle tumbling is paused** (#138): on
  the washers and washer-dryers a Pause in the end-of-cycle tumbling (Keep Fresh or
  anti-crease) stops the drum but leaves the machine at the end of the cycle, and the
  switch read only the pause mode, so it stayed off. It now reads on there too, as the
  official app shows the cycle paused; after a Stop or at rest it stays off.
- **Portuguese and Brazilian Portuguese translations are complete again**: the heat pump
  water heater entities, the eco schedule service and their error messages showed in
  English; they are now translated.
- **German, Spanish, Polish and Dutch translations**: setup, options, entities, services,
  error messages and repair notices are now shown in these four languages.
- **The sign-in screen no longer shows a warning emoji**: the notice that the integration
  is unofficial stays, as plain text, in every language.

## [5.30.0] - 2026-11-12

**Changes**

- **The air conditioner energy sensor reads the counter in Wh; its value drops 1000 times**
  (#147): the appliances that meter report watt-hours and the sensor declared them as kWh,
  1000 times too much. It still shows kWh. **Existing installations:** at the update the
  value falls to a thousandth, Home Assistant's statistics read that as a meter reset, and
  the energy recorded before the update stays 1000 times too high. To correct the past
  figures use Developer tools → Statistics on that sensor (adjust the sum). Applied to
  every air conditioner; the ones that report 0 are unchanged.
- **New power sensor on the air conditioners that report it** (#147): the power the unit
  draws, in W, on the models whose cloud state carries it (seen on the 2026 Flexis and on
  other recent series). Updated at most once every 30 seconds while the unit runs.
- **The cleaning counters survive an empty or partial maintenance answer** (#138): each
  good answer is laid over the ones before, as the official app's store does, so a
  counter missing from one answer keeps its last value instead of going unknown.
- **The maintenance read sends the appliance type too, as the official app does** (#138):
  the request for the cleaning counters carried only the appliance's address, the app's
  carries the type as well.
- **A statistics answer whose washes counter went down is discarded as stale** (#138): the
  cloud alternated the current statistics with an older version that carried no error, and
  the washes counter swung between the two every minute. The last statistics are kept, the
  diagnostics file says `rejected: stale` and the cycle timeline gets a row. After ten such
  answers in a row the lower counter is taken as the new value.
- **A maintenance answer carrying an error is discarded and the last cleaning counters
  kept** (#138): the cloud answered the maintenance service with a 200 that carried an
  error code and no cleaning counters at alternate polls, the drum, filter and drawer
  cleaning binary sensors went unknown and the error fields entered the statistics. The
  diagnostics file says `maintenance_rejected` and the cycle timeline gets a row.

## [5.29.0] - 2026-11-08

**Changes**

- **The Laundry Centre is supported, read-only** (#124): a Haier washer and dryer under one
  appliance is set up as one device with a Washer and a Dryer child device. Sensors: state,
  remaining time, programme name, phase, errors, totals and energy; binary sensors: remote
  control, door, lock, pause, auto detergent, auto softener, dryer anti-crease time. No
  commands yet.
- **The programme name follows the cycle the cloud describes** (#130): a cycle started on the
  panel is named exactly, a favourite is named as the favourite, a shared code resolves to
  its dashboard programme, and the name stays after the end while the machine keeps the
  code. A push that starts or ends a cycle triggers a context read a few seconds later, so
  the name and the options follow within seconds instead of at the next poll.
- **At rest, the programme select shows the programme Start would send** (#130), the
  selected or last recovered one, no longer the code the idle machine reports; during a
  washer's end-of-cycle tumbling it keeps the cycle's programme. An automation that reads
  the select while the machine is idle may see a different value than before.
- **A cycle started on the panel points the active programme at the cycle the machine
  runs** (#138): the option selects show that programme's lists and values during the
  cycle, and a Start from Home Assistant without reselecting sends that programme. The
  diagnostics file records it as `panel`.
- **New anti-crease and Best Ironing switches and a drying time select on tumble dryers**
  (#142), all disabled by default: enable them by hand in the entity settings. Anti-crease
  and Best Ironing exclude each other, as in the official app; Best Ironing sets the dry
  level to Iron dry and gives the programme's own level back when switched off. A drying
  time sends dry level 0, and a level chosen afterwards sends drying time 0, exactly the
  pair the app sends; the time select reads unknown while the programme dries to a level.
- **Climate and water heater expose the `native_*` temperature properties beside the old
  names** (#144): the deprecation warnings of Home Assistant 2026.11 disappear, the values
  do not change.
- **French translation** (#143).
- **A statistics answer carrying an error body is discarded and the last statistics kept**
  (#138): the cloud answered the statistics service with a 200 that mixed an error with
  stale values at alternate polls, and the washes counter swung every minute. The
  diagnostics file says `rejected` and the cycle timeline gets a row.
- **The message after a command that could not be refreshed now says the refresh failed,
  not the command.**
- **Washers, washer-dryers, dryers and dishwashers read their statistics from the endpoint
  the official app uses** (#138): `/commands/v2/statistics` is tried first and, when it
  fails or answers nothing, the previous `/commands/v1/statistics` answers instead until
  the integration is reloaded. The diagnostics file says which one answered and why.
- **A value the appliance reports for the first time is shown as soon as it is pushed**
  (#138). A parameter the cloud had never listed used to wait for the next poll, up to a
  minute; it is now taken from the push itself, as the official app does. The cycle
  timeline marks such rows as `new`.
- **A washer start with a stain now also says a stain was chosen, as the official app
  does** (#138): beside the stain code it sends the flag the app adds, on washers and
  washer-dryers whose schema has it. Starts without a stain are unchanged.
- **New stain-type dropdown and anti-crease switch on washers whose schema offers them**
  (#138). Both are disabled by default: enable them by hand in the entity settings. They
  are experimental, added to measure what the machine does with them. The stain dropdown
  is not offered on a washer whose programmes tie a stain to a temperature, because there
  the order of the choices can make the start fail.
- **During a cycle, Keep Fresh and the stain type show what the cycle was started with**
  (#138), as the official app does. The washer does not report either while it runs, so
  the Keep Fresh switch of a cycle started with it went back to off about a minute after
  the start. On washers and washer-dryers, for a cycle started from Home Assistant or the
  app, the switch, the stain dropdown and the stain sensor now read the cycle's own values
  until it ends; a cycle started on the panel still shows what the machine reports.
- **The diagnostics file of washers, washer-dryers, dryers and dishwashers now carries a
  timeline of the last cycles** (#138): what the machine reported and when, and what was
  sent, so one download explains a whole cycle. It is kept in memory: reloading the
  integration keeps it, restarting Home Assistant starts it over.
- **The cycle timeline also shows what the statistics added after each cycle and what
  the cycle's entities showed** (#138): the load the washer measured and the one it
  suggested, the counters that moved, and each state the Keep Fresh switch and phase,
  the stain dropdown and sensor, the phase, the programme and the machine state took, how
  long each start was expected to last and when the machine actually started the cycle,
  and whether the machine executed each start, stop, pause or resume and how long after
  the cloud accepted it. A table of the cycle's phases sums it up, with the time left,
  the water and energy used and the temperature at the start of each.
- **The diagnostics file now says where each programme option's value came from** (#138),
  for every appliance with option entities: your pending choice, what the programme
  prescribes, the running cycle, the machine's report or the last command. Unlike the
  timeline, it starts over when the integration is reloaded.

## [5.25.0] - 2026-09-11

**Changes**

- **Picking a programme now presets the options that programme calls for** (#98). With a
  programme selected and an option you have not touched, the switches, the dropdowns and
  the delayed start show what THAT programme prescribes instead of the settings the last
  cycle finished with: choosing a programme that calls for an extra rinse turns the extra
  rinse on. Anything you set yourself still wins, and with no programme selected nothing
  changes at all.
- **Starting a programme you have just re-selected no longer repeats your last cycle.**
  The options of a programme were kept from the last time you ran it and sent again on
  every later start, whatever the programme itself says, because nothing ever put them
  back. Re-selecting a programme now starts it at its own settings. The two ways to
  repeat a cycle are unchanged and are the ones the official app has: press start
  WITHOUT re-selecting the programme, or use a favourite, which is never rebuilt.

## [5.24.0] - 2026-09-09

**Changes**

- **The device diagnostics now report what each programme would START an option at**,
  not just whether the option exists. The section shipped in 5.23.0 printed a value only
  for the options a programme pins, so for a settable one it said the control is there
  and never what the programme would set it to -- which is the half that matters for
  #98. Both lists now carry a value, and both read it from the appliance's own catalogue
  rather than from the running command: a dump taken after a cycle would otherwise report
  your own past choice as the programme's prescription. An option the catalogue says
  nothing about is reported as nothing, instead of the placeholder the engine keeps
  internally so its readings are never empty.

**Fixes**

- A MAC address sitting exactly on the length limit of a reported value could be cut
  before it was masked, and travel in the clear. It is masked first now.

## [5.23.0] - 2026-09-08

**Fixes**

- **The washer's option controls described the wrong programme** (#98). Selecting
  "Delicati" and then "Intensivo 40 C" left every spin speed, temperature, soil level and
  delayed-start bound exactly as it was: none of the three control types looked at the
  programme you had picked. Selecting a programme stores your choice and swaps nothing --
  the swap happens when you press start -- and on every load addhOn re-points the start
  command at the programme the cloud last accepted, so the controls were describing the
  cycle that had FINISHED. Proven in the debug log attached to the issue: the appliance
  reported the same finished programme on all seven polls while the pending choice moved
  through five different ones, and the delayed-start bounds offered for the whole session
  were the finished cycle's. Each control now reads the schema of the programme you
  selected, which the appliance publishes per programme and addhOn already held in
  memory -- and which is where the official app rebuilds its own option list from on
  every programme change.

**Changes**

- The device diagnostics gained a section listing, per programme, which options that
  programme exposes, which it pins and which it leaves settable. It is what made the
  above provable on a real appliance instead of on a fixture.

## [5.22.1] - 2026-09-05

**Fixes**

- **A washer-dryer's wash-and-dry programmes no longer start as wash-only** (#99). The
  drying level was being forced to zero, and locked there, before you ever saw the
  control: every wash-and-dry programme carries a rule that reads "with the dry option
  off, the dry level is zero", and addhOn was applying it while it built the command
  rather than when something actually switched the dry option. The official app never
  applies that rule -- it ships on the programmes that CAN dry, and it describes where
  the dry switch starts, not what the programme is allowed to do. Rules now apply when a
  value changes, which is what they are for. Setting a dry level that the appliance
  accepts no longer fails with "Allowed values: ['0']", and a wash-and-dry cycle runs the
  drying it was asked for.

## [5.22.0] - 2026-09-05

**Changes**

- Command-catalog recovery for issue #94 now sends `seriesVersion` and the Home
  Assistant base language, distinguishes an empty or invalid catalogue from success,
  retries required refrigeration catalogues during initial hydration, and can reuse a
  validated snapshot stored per config entry. Controls remain driven by the catalogue
  returned for each appliance; this does not assume that every H4F306SDH1 exposes the
  same commands. Cache reuse now also requires the appliance `code`; fallback with
  incomplete firmware or series metadata expires after 30 days, storage synchronization
  cannot fail setup or polling, and entry deletion retries transient storage failures.
- **An unusable command catalogue no longer costs you the whole integration.** If the
  cloud returns a catalogue addhOn cannot read and there is no stored snapshot to fall
  back on, that appliance is kept with its sensors working and only its command
  entities missing -- addhOn retries the catalogue once before creating any entity, and
  then carries on. Previously this could stop the entry from loading at all on an
  account with a single appliance.
- **A stored catalogue is no longer reused forever.** Any snapshot older than 180 days
  is discarded even when the firmware and series still match, because the cloud can
  change what it returns without changing either. The 30-day limit on snapshots with
  incomplete firmware or series metadata is unchanged.
- The stored catalogue file is now marked private, so it is redacted where Home
  Assistant redacts private storage. It is keyed by MAC address and holds the appliance
  code, its firmware and series identifiers and the catalogue itself.
- Failing to write the catalogue cache no longer discards a catalogue that was fetched
  successfully, and an unchanged cache is no longer re-serialized on every poll.
- A Hong Kong installation asks the catalogue endpoint for `zh-hk` instead of having its
  language truncated to `zh`.
- **A fridge's drawer is recognised from the setting the app itself reads.** Some
  refrigerators describe the My Zone drawer only through the `tempSelZ3` setting -- as a
  list of choices, which is exactly where the official app takes the drawer's mode list
  from -- without listing the compartment among the model's zones. Those drawers now get
  the named mode selector (0 °C fresh, Quick cool, Fruit and vegetables) instead of a
  bare temperature box showing the raw number. A drawer whose `tempSelZ3` is a
  temperature range keeps its slider, unchanged.
- **The fridge program dropdown is no longer removed when the per-mode controls do not
  replace all of it.** It used to step aside as soon as any mode switch or drawer
  selector existed, which on an unusual catalogue could leave the remaining programs with
  no control at all -- and its removal is permanent. It now steps aside only when the
  switches, the drawer selector and the preset buttons together cover every program the
  appliance offers. When they do not, it stays and lists only what they leave out, so no
  two controls ever command the same thing.
- **Moving a fridge temperature while a mode is running now switches that mode off**,
  the way the official app does, instead of only refusing. Previously the error told you
  to turn the mode off first, which was impossible when the appliance does not offer a
  switch for it -- every zone temperature stayed read-only until you walked to the
  appliance. addhOn now switches the running modes off and asks you to set the
  temperature again. Where the refrigerator cannot switch a running mode off at all, the
  temperature is still refused, and the message now says that the appliance offers no
  remote way to do it rather than pointing at a control that is not there.
- **Fridge readings hidden behind a switch come back if the switch does not.** Super
  Cool, Super Freeze, Auto-set, Holiday and the My Zone mode reading are hidden when the
  same appliance also gets a control for them. That was written once and never revisited,
  so an appliance that later started up without its command catalogue lost the control
  and kept the reading hidden -- both gone, with nothing said. The reading is now given
  back whenever its control is missing. A reading you disabled yourself stays disabled,
  and one given back keeps the name your own registry row carries.

**Fixes**

- **A zone temperature is no longer accepted and then silently undone.** Auto set, Super
  cool and Holiday each pin the fridge zone to a temperature of the appliance's choosing;
  a value sent from Home Assistant was taken by the cloud and overwritten by the
  appliance, with nothing said. The write is now handled by the mode-clearing behaviour
  described above instead of going out to be discarded.
- **Turning the fridge program dropdown off no longer switches off unrelated modes.**
  On a refrigerator that keeps the dropdown alongside the new mode switches, selecting
  `off` sent a reset that cleared Super Cool, Super Freeze, Auto-set and Holiday all at
  once, so stopping one thing switched off modes you had set from another control. It
  now clears only the modes it lists. This is also what the phone app does: its own
  command history sends one mode per message, never the four-way reset.
- **A refused fridge command is reported in your language.** Starting a mode that the
  cloud rejected produced an untranslated "Can't send command"; switching one off, on the
  same appliance, produced a proper message. Both now answer the same way.

## [5.21.1] - 2026-08-28

**Fixes**

- **The My Zone mode reading is kept, hidden, instead of being deleted** (#93). 5.21.0
  removed it from the registry wherever the new writable selector replaced it, which ends
  its history and cannot be undone. It is now hidden instead: the duplicate disappears
  from the dashboard just the same, the recorded history survives, and one click in the
  entity settings brings it back.

## [5.21.0] - 2026-08-28

**New Features**

- **A fridge's modes are no longer one dropdown** (#93). Super Cool, Super Freeze,
  Auto-set and Holiday are four separate settings on the appliance, not four values of
  one setting: the reporter pointed out that the app lets My Zone sit at 0 °C while
  Super Cool runs, and the appliance's own command catalogue agrees -- each mode writes
  exactly one register and clears nothing else. They are now four switches, one per
  mode, that can be on together. Turning one off clears only that mode, which is what
  the official app does and what the single dropdown did not: its "off" sent the reset
  that clears all four at once, so switching Super Cool off also switched Auto-set,
  Super Freeze and Holiday off.
- The **My Zone drawer's mode is now settable** on the fridges whose catalogue carries
  it -- 0 °C fresh, Quick cool, Fruit and vegetables. It has no "off" because the
  appliance has none: the drawer is always in one of its own modes.
- The fridge's **downloaded presets** (Daily use, Extra cold, Extra ice, High
  efficiency, Special food) each get a **button** that sends the preset. They are
  buttons and not switches because the appliance keeps no record of which one ran: the
  official app can only show the last one you sent from that phone.
- **Zone temperatures are set with a slider** instead of a free-text box, over exactly
  the degrees the appliance allows -- 1 to 9 for the fridge zone, -24 to -14 for the
  freezer on the reported model. The wine cooler, the oven and the cooker hood keep the
  box, and so does a zone whose temperatures the appliance publishes as a fixed list of
  choices.

**Changes**

- The single fridge **program dropdown is no longer created** where the per-mode
  controls above can be built, which is every fridge we have seen a diagnostics dump
  for. Automations calling `select.select_option` on it must move to the new switches,
  to the My Zone select, or to the preset buttons. It stays, unchanged, on a fridge
  whose catalogue offers only downloaded presets.
- The four fridge mode **readings** (`binary_sensor`) stay, and are **hidden by default
  on a new install only where a switch really replaces them** -- a fridge whose appliance
  cannot clear a given mode on its own keeps that reading visible, because nothing there
  took its place. Nobody loses one either way: a reading already in your registry keeps
  working, and a hidden one is one click away in the entity settings.
- The four readings are also **renamed** -- "Super cool (reading)" and so on -- so the
  reading and the switch that acts on the same mode are no longer two entities with one
  name on the same device.
- The zone **setpoint controls are renamed** to say what they are ("Zone 1 target
  temperature"), which they previously shared word for word with the measured-temperature
  sensor beside them.
- **The old program dropdown is removed from the entity registry** where it was replaced,
  instead of being left behind as an unavailable entity with a "?" badge, and a **repair
  notice** tells you it happened and what replaced it. Worth reading if you automated it:
  a call to an entity that no longer exists does not fail -- Home Assistant logs a warning
  and reports the service call as successful, so the automation keeps running and does
  nothing. The removal is deliberate and cannot be undone: the entity's history ends
  there. On a fridge that keeps the dropdown, nothing is touched.

**Fixes**

- **A four-door fridge now gets its fourth door** (discussion #94). The zone was already
  reporting its temperature; only the door was missing, on an appliance that publishes it.
- **My Zone mode no longer reports a whole-appliance preset as the drawer's state.** On
  a fridge whose downloaded presets also write the drawer's register, the mode sensor
  answered with the first preset that happened to write the same number.
- **A drawer that has modes no longer also offers a target temperature.** On the models
  that declare both, two controls wrote one register and the temperature one published
  0, 2 or 5 as degrees Celsius -- "a drawer set to 0 °C fresh reads 0 °C".
- A favourite you saved on the appliance is no longer mistaken for one of its standard
  programs by the classifiers that decide which controls to build.

## [5.20.0] - 2026-08-27

**New Features**

- **A fridge reports its fault register and its My Zone drawer mode** (#93), two values
  the appliance publishes and addhOn had never read.

**Changes**

- **The two debug switches are now admin-only** (#92, raised in the HACS default review).
  They write the same process-wide log level the debug services do, and those services
  were already admin-only, so the two routes to one capability disagreed about who may
  use it. The Reset debug button stays open on purpose: it only turns the logging off.
- **The diagnostics no longer accuse your appliance of hiding fields addhOn itself
  wrote** (#93). The reporter's fridge dump listed five values as "returned by the API
  and unmapped", and three of them were addhOn's own output, written into the same
  dictionary a moment before the dump read it. Those names are now reported separately
  and kept out of the coverage ratio, so the one list the section calls its gold signal
  measures the device again.
- Two of those three, a per-zone mode addhOn derived itself, are **gone** (#93). Haier
  publishes no such field -- it appears nowhere in the official app -- nothing in addhOn
  ever read them, and the per-zone mode the app really does compute follows different
  rules per zone and per model, so a flat two-zone table was wrong for a whole family of
  appliances.
- The supported-devices and tested-hardware section was removed from the README, and
  CONTRIBUTING no longer tells contributors to bump the manifest version by hand: the
  release automation writes it and refuses a release whose manifest and tag disagree.

## [5.19.2] - 2026-08-26

**Fixes**

- **A fridge's My Zone drawer no longer reports an impossible temperature** (#75). Two
  models publish the drawer's measured temperature about 38 °C below reality while its
  setpoint stays correct -- a drawer set to -5 °C reported -43 °C -- and the other zones
  of the same appliance are exact, so nothing about the appliance as a whole was wrong.
  The reading is a real measurement and not the setpoint echoed back: with the setpoint
  changed in one step, the reading did not follow it, it walked down one degree every
  seven minutes towards its new resting point. Opening that drawer, and nothing else,
  settles which probe it is -- the reading climbs while the drawer is open and falls
  back once it is shut, which is the opposite of what a cooling coil does. Corrected, it
  rests exactly on the temperature the drawer is set to.
  The correction is applied only where a device proves it needs it, and never to the
  fridge or the freezer zone. The reading has to be impossible for the band its own
  drawer setpoint declares -- colder than any probe overshoots -- and adding the 38 °C
  back has to land it inside that band again, so a drawer that is merely very cold is
  left alone and a probe reporting nonsense is reported as it arrived rather than being
  made to look sane. A fridge that reports its drawer correctly is passed through
  untouched, and if the cloud ever fixes the reading at the source, the next Home
  Assistant start simply stops correcting it.

## [5.19.1] - 2026-08-25

**New Features**

- Cooker hoods (`HO`) gain a **power switch** (#83). The hood has three states, and the
  integration used to model only two of them: the control panel dark, the panel lit with
  the fan stopped, and the panel lit with the fan running. While the panel is dark the
  appliance ignores every speed and light command it is sent. The new switch owns the
  panel — switching it on is the remote equivalent of tapping the glass, switching it off
  stops the hood and darkens the panel — while the fan entity owns the other axis.

**Fixes**

- **Switching the hood's fan off no longer switches the whole hood off** (#83). It used
  to send the appliance's stop command, which darkened the control panel — and from the
  dark panel nothing Home Assistant sent afterwards had any effect, so the hood could be
  switched off exactly once and then had to be woken by hand at the appliance. The fan
  now writes a wind speed of zero, which is what the official app's slider does at its
  bottom notch: extraction stops, the panel stays lit, and the light keeps whatever state
  it was in.
- **The hood's speed control now wakes a sleeping hood** instead of being ignored. Speed
  changes travel on the same command the official app uses, which carries the "panel on"
  flag with them.

**Known Behaviour**

- **The hood's power switch turns the light off with it.** That is the device's own
  declaration, not a choice of this integration: its stop command pins the light to `"0"`
  as a fixed value. Stopping only the fan, with the light left alone, is what the fan
  entity now does — this note replaces the 5.18.0 one that described the old behaviour.

## [5.19.0] - 2026-08-24

**New Features**

- **The account's own Download diagnostics button returns the account dump.** It could
  only ever answer `{"generated_at": ...}`, on every install, and hardest in the one case
  it matters most: on an account with no appliances that service device is the only
  device there is, so its broken button was the only button to press. It is how an empty
  report reached us instead of the self-contained dump 5.17.0 had shipped for exactly
  that situation.
- **An account that owns nothing is now told apart from a module that failed and from a
  session that resolved to somebody else's account.** All three used to produce the same
  sentence -- the cloud answered, the list was empty -- and an investigation open for
  weeks could not separate them from a dump. The report now carries what the cloud itself
  declared about the call, whether the appliance-list module reported success, whether the
  server handed back a replacement token, and whether our own session identity matches the
  appliances returned. No key name and no value from any of it: a count and a verdict.
  Family sharing is not a fault, and the wording says so -- an appliance shared with you
  is stamped with its owner's account, which is normal and is reported as a boundary, not
  as a diagnosis.

**Fixes**

- **A malformed appliance list can no longer take the whole integration down.** The
  parser promised to answer with an empty list on any unexpected shape and did not keep
  the promise for one shape, which escaped as an error out of setup naming nothing a
  reporter could act on.
- **The logs describe a rejected response without quoting it.** A public warning carries
  the shape of what arrived rather than a masked copy of the body, a value that happens to
  be used as a key is redacted like any other value, and the summary's own key names
  follow the same rule.

## [5.18.0] - 2026-08-24

**New Features**

- Cooker hoods (`HO`) gain their first controls (#83): a fan entity for the extraction
  speed, one step per level the device declares, plus switches for the light and for the
  delayed switch-off and a number for how many minutes that delay runs. Everything is
  read from the hood's live command schema, so a model that does not declare a parameter
  gets no entity for it.
- Induction hobs (`IH`/`HOB`) gain the one control the cloud lets a remote client
  change (#84): a select for the **power intake limit**, in kW. Per-zone readings arrive
  alongside it — power level, pan detection, zone on, residual heat, per-zone errors and
  remaining time — with the plate temperatures, program code and phase, flex-zone
  bridging and the hob timer behind the *experimental* option, because the only hob
  observed has never reported anything but zero for them.

**Breaking Changes**

- An induction hob used to be registered as **five** Home Assistant devices: the hob
  itself and four per-zone clones. It is now one device, which is what it is. The clone
  devices and every entity on them are **removed automatically** on upgrade; their
  entity IDs (the ones carrying `_z1` … `_z4`) disappear, and **any automation, script,
  dashboard card or template naming one of them breaks**. There is no one-to-one rename
  available: the clones duplicated readings that the surviving hob device already
  publishes under its own IDs, so an automation has to be repointed at the hob's own
  entity rather than at a renamed clone.

**Known Behaviour**

- **Turning the hood's fan off also turns its light off.** This is the device's own
  declaration, not a choice of this integration: the hood's `stopProgram` command pins
  `lightStatus` to `"0"` as a fixed value, and the official app behaves the same way.
  Switch the light back on after stopping the fan if you want it lit.
- **The hob's power limit is a cap on the WHOLE appliance, not the power of one zone.**
  It is the maximum the hob may draw, in kW, and lowering it while cooking reduces the
  power available to the zones. It cannot switch a zone on, off or up — the cloud schema
  exposes no way to do that at all.
- **A hob may refuse the command.** The hob of issue #84 reports `remoteCtrValid = 0`
  and has done since 2025-04-20, which usually means remote control is disabled on the
  appliance itself. The select is still offered — no other writable entity in this
  integration hides itself behind that flag — so a refusal surfaces as a "command
  rejected" error rather than as a missing control.

## [5.17.0] - 2026-08-24

**Diagnostics**

- The downloadable diagnostics now say WHERE the appliance-list read stopped. A dump
  reading `"appliances": []` with a null `last_error` used to be compatible with six
  different states and named none of them; the new `last_fetch` block carries the HTTP
  status, the outcome, the path segment the walk stopped on, the node type, the raw list
  length, and what setup then made of it (expanded, built, skipped by reason, kept
  degraded). `count: 0` now means one thing only: the cloud returned an empty list.
- A dump taken after a FAILED setup reports why it failed. It used to answer
  `{"status": "client_absent"}` -- the same answer given while Home Assistant is still
  retrying -- so the per-phase ledger and the appliance-list census were unreachable in
  the one file a reporter can produce for a failed setup. `last_error` now answers
  `setup_failed` with the classified code, the phase and the phase ledger.
- The record is dropped when the config entry is removed.

**Fixes**

- A census property raising while a session is torn down no longer keeps a failed setup
  from closing its client (a leaked loop thread and aiohttp session).
- Malformed appliance data and a failed appliance-list request are reported instead of
  collapsing into the same empty result.

**Privacy**

- Every value the new block emits is a token from a set written in this integration's own
  source, a range-checked integer, a shape-checked ADDHON label, or a validated instant.
  No key name and no string chosen by the cloud reaches the document.

## [5.16.0] - 2026-08-21

**New Features**

- MQTT and integration logging controls now require administrator access.
- Password fields in setup and reauthentication flows are displayed as masked inputs.
- Added complete English translations across configuration, authentication, options, services, diagnostics, entities, and error messages.

**Bug Fixes**

- Improved protection for logging controls against unauthorized access.

**Improvements**

- Updated the integration to version 5.16.0 and streamlined its runtime requirements.

## [5.15.0] - 2026-08-16

**New Features**

- Added privacy-safe poll diagnostics showing appliance counts, retained items, and categorized failures.
- Added the latest poll census to configuration diagnostics.
- Improved error reporting by distinguishing unavailable clients from healthy accounts with no appliances.
- Sensitive or unrecognized configuration values are now redacted.

**Bug Fixes**

- Prevented poll data from a previous session from appearing after a new setup.

**Tests**

- Added coverage for poll outcomes, error labeling, privacy safeguards, and diagnostic redaction.

## [5.14.1] - 2026-08-15

**Bug Fixes**

- Improved compatibility for air purifier switch entities with Home Assistant’s standard entity metadata.
- Ensured switch device-class information is handled correctly when entities are added.
- Preserved compatibility for existing legacy settings switches.

**Tests**

- Added coverage for entity registration, metadata handling, and device-class lookup.

**Chores**

- Updated the integration version to 5.14.1.

## [5.14.0] - 2026-08-15

**New Features**

- Improved support for air conditioners that use program-based power and mode controls alongside settings-based temperature and fan controls.
- Ancillary command data now includes only explicitly valued parameters, while preserving valid zero values.

**Bug Fixes**

- Corrected command handling for models exposing both program and settings controls.
- Prevented unconfigured ancillary parameters from being sent.

**Chores**

- Updated the integration version to 5.14.0.

## [5.13.0] - 2026-08-15

**Bug Fixes**

- Improved air purifier mode handling so the off state is correctly recognized without being treated as a user-selectable mode.
- Strengthened log privacy protections by consistently redacting additional identity-related fields, including nested data and varied key formatting.

**Quality Improvements**

- Added safeguards in local validation and pull request checks to prevent unwanted authorship metadata from entering project history.
- Expanded automated coverage for privacy protections and authorship-metadata checks.

## [5.12.0] - 2026-08-11

**New Features**

- Added clearer setup progress and timing diagnostics, including phase history and summaries.
- Added appliance model metadata to diagnostics.
- Appliances with temporary connection issues can be rehydrated during updates.
- Added improved retry handling for transient authentication and connection failures.

**Bug Fixes**

- Improved timeout classification and guidance for authentication and session refresh failures.
- Removed duplicated error-code prefixes from displayed messages.
- Improved handling of partially unavailable appliances and purifier controls.

**Documentation**

- Updated diagnostics documentation for model metadata.

**Release**

- Updated the component version to 5.12.0.

## [5.11.0] - 2026-08-05

**New Features**

- Diagnostics now provide detailed appliance entity inventories, including platform status and entity availability states.
- Inventory details are included in both configuration-entry and device diagnostics, with limits to prevent excessive output.

**Bug Fixes**

- Corrected air-purifier light mappings: off, low, and high now correspond to raw values 0, 1, and 2 respectively.

**Chores**

- Updated the integration version to 5.11.0.

## [5.10.0-beta1] - 2026-08-02 — pre-release

**New Features**

- Air purifier panel lights are now controlled through a select entity with Off, Low, and High options.
- Program names are translated into readable labels using localized catalogs, with graceful fallback to original values.
- Improved recovery of previously selected program categories.

**Bug Fixes**

- Carbon-monoxide status now correctly reports the cleared state.
- Errors affecting one appliance no longer prevent switches for other appliances from loading.
- Obsolete panel-light entities are cleaned up automatically.

## [5.10.0-beta] - 2026-07-30 — pre-release

Add transactional command dispatching, detailed command diagnostics, and air purifier (AP) support (fan, light, switches, aroma control, experimental entities, and diagnostics) while tightening options handling, Home Assistant stubs, and release tagging.
New Features:
- Introduce full Home Assistant support for air purifiers, including sensors, binary sensors, fan, light, switches, aroma select, timing numbers, and translations for all new entities.
- Add an experimental options toggle that gates AP experimental entities and behaviors without affecting standard functionality.
- Provide passive diagnostics for future AP capabilities by capturing unmapped command parameters, enum value deltas, and unhandled live states.
Bug Fixes:
- Fix the transactional dispatcher to canonicalize exact payloads, roll back only its own parameter mutations, and leave concurrent MQTT-driven updates intact on failure.
- Harden command diagnostics and MQTT correlation to avoid misattributing updates, handle deep or cyclic structures safely, and strictly bound logged data and identity exposure.
- Ensure options updates reapply log levels only when debug toggles change, reload entries only when experimental support changes, and preserve unknown option keys across updates.
- Correct Home Assistant test stubs to avoid clobbering shared base classes or incomplete enums that previously caused order-dependent or missing-device-class issues.
- Refine release tag handling so beta and numbered beta tags are correctly recognized and never published as stable releases.
Enhancements:
- Extend the Hon client to expose a dedicated `CommandDispatcher` and synchronous patch-dispatch helper that run patches on the internal event loop.
- Enhance engine commands and appliances with canonical exact payload handling and targeted shadow sync helpers to support transactional dispatch paths.
- Improve diagnostics output with richer per-appliance blocks, including AP-specific coverage and future capability signals, while maintaining strict redaction.
- Tighten entity translation tests to enforce option-screen parity, AP key lists per platform, capitalization/style rules, and semantic constraints on labels.
Build:
- Update the release-policy script to support numbered beta tags and drive prerelease detection with a regex-based beta suffix matcher.
Tests:
- Add extensive unit and integration-style tests for the transactional dispatcher, command diagnostics, MQTT correlation, AP entities, options flow, diagnostics coverage, translations, and stub hygiene.
- Introduce contract fixtures and tests that exercise AP intents and dispatcher behavior end-to-end against real engine command objects and snapshots.

## [5.9.3] - 2026-07-24

**New Features**

- Added clearer detection of post-login account steps, including password changes and consent pages.
- Added a dedicated error message instructing users to complete required account actions on the hOn website or app.
- Expanded optional authentication diagnostics with page identity and actionable failure details.

**Bug Fixes**

- Prevented MFA cleanup from being skipped when a configuration flow is removed.
- Improved handling of incomplete or unexpected login redirects.

**Documentation**

- Documented post-login interstitial handling and updated protocol guidance.

**Chores**

- Updated the integration to version 5.9.3.

## [5.9.2] - 2026-07-24

**New Features**

- Added an optional authentication diagnostics option to sign-in and reauthentication forms.
- When enabled, failed sign-ins can record bounded, sanitized technical details in Home Assistant logs without credentials, tokens, or personal data.
- Added support for diagnostics across redirects, token exchange, refresh, and MFA flows.

**Documentation**

- Added the HWS77GDAU1 WineCooler to the tested hardware list.
- Updated English and Italian form descriptions.

**Chores**

- Updated the integration version to 5.9.2.

## [5.9.1] - 2026-07-21

**Bug Fixes**

- Improved synchronization of appliance settings when values are missing, unknown, or not aligned with permitted increments.
- Off-grid numeric values are now adjusted to the nearest valid setting, while values outside allowed limits are clamped safely.
- Added clearer handling when a setting value cannot be applied.

**Tests**

- Added coverage for grid snapping, boundary values, and shadow-setting synchronization.

**Chores**

- Updated the integration version to 5.9.1.

## [5.9.0] - 2026-07-21

**New Features**

- Added wine-cooler interior light controls.
- Expanded settings-based switch support across compatible appliances.

**Bug Fixes**

- Improved handling of rate-limit and server errors, including retry and authentication behavior.
- Redacted appliance names in device summaries and diagnostics.

**Maintenance**

- Updated the component version to 5.9.0.
- Expanded validation and regression coverage for switches, diagnostics, and error handling.

## [5.8.3] - 2026-07-14

No release notes were published for this version. Diff: [v5.8.2...v5.8.3](https://github.com/tis24dev/addhOn/compare/v5.8.2...v5.8.3)

## [5.8.2] - 2026-07-10

No release notes were published for this version. Diff: [v5.8.1...v5.8.2](https://github.com/tis24dev/addhOn/compare/v5.8.1...v5.8.2)

## [5.8.1] - 2026-07-07

No release notes were published for this version. Diff: [v5.8.0...v5.8.1](https://github.com/tis24dev/addhOn/compare/v5.8.0...v5.8.1)

## [5.8.0] - 2026-07-06

**New Features**

- Added support for more appliance control modes, including program-based AC power/mode handling and improved program selection.
- Diagnostics now better hide sensitive device details in shared reports.

**Bug Fixes**

- Improved reliability when changing settings or starting programs, including safer rollback if a command fails.
- Fixed re-authentication and login handling so recovery is more stable.
- Prevented crashes from unexpected device data and improved availability/status accuracy.

**Chores**

- Updated the integration version.

## [5.7.2] - 2026-07-05

No release notes were published for this version. Diff: [v5.7.1...v5.7.2](https://github.com/tis24dev/addhOn/compare/v5.7.1...v5.7.2)

## [5.7.1] - 2026-07-02

**New Features**

- Expanded the list of tested hardware in the README with additional refrigerator and oven models.

**Bug Fixes**

- Improved how supported value ranges are handled, making setpoints more reliable across decimal, offset, and boundary cases.
- Prevented overly large or malformed ranges from causing excessive processing.
- Reduced drift and overshoot when generating available values.

**Chores**

- Bumped the integration version to 5.7.1.

## [5.7.0] - 2026-06-30

**New Features**

- Added new AC fan-direction controls for vertical and horizontal louver positions, including swing and position-based options.
- Expanded language support for these new select options in English and Italian.

**Bug Fixes**

- Improved how current appliance states are shown for fridge program selection, especially for edge cases and inactive modes.
- Tightened option handling so unsupported choices are not shown or sent.

## [5.6.0-beta] - 2026-06-29 — pre-release

**New Features**

- Added a new fridge/cooling program selector with live program options and an off state.
- Expanded language support for the new selector in English and Italian.
- Updated the project header with sponsor and donation badges.

**Bug Fixes**

- Improved device command handling so program changes are sent reliably and reflect the latest available options.

**Documentation**

- Added more real-hardware examples to the supported devices list.

## [5.5.0-beta] - 2026-06-28 — pre-release

**New Features**

- Added writable washer/dryer “program option” controls (select, switch, and numeric delay/option values) for supported models.
- Changes are buffered and automatically applied when you start the selected program.

**Bug Fixes**

- Improved validation and error handling for option values (prevents off-grid/invalid selections).
- Pending options are now applied reliably and only cleared after a successful start.

**Documentation**

- Updated English and Italian translations for the new program-option controls.

## [5.4.0] - 2026-06-26

**New Features**

- Added a new “Refresh now” service to trigger an immediate cloud update for all configured devices.
- Expanded documentation to highlight 2FA login support and multilingual availability.

**Bug Fixes**

- Improved device connectivity handling for more reliable online/offline status.
- Climate controls now avoid guessing unsupported heating/cooling and fan modes.
- Sensitive device details are now better redacted in logs.

**Chores**

- Updated the integration version.

## [5.3.0] - 2026-06-25

**New Features**

- Added two-factor (email OTP) sign-in and reauthentication with a dedicated code entry step, including resend support.
- Persist and reuse OAuth refresh tokens across restarts and runtime refresh/reauth token rotations to avoid full relogins.

**Bug Fixes**

- Improved MFA challenge handling so flows can resume correctly without losing the active session.
- Enhanced error classification and diagnostics with login phase and MFA status details.

**Documentation**

- Updated English and Italian UI text for 2FA steps and MFA-related messages.

**Tests**

- Added/expanded coverage for refresh-token persistence, MFA flows, diagnostics, and error routing.

## [5.2.0] - 2026-06-24

**New Features**

- Optional “minimal/validation” setup mode speeds configuration flow typing and reduces unnecessary data loading.
- AC write-path enhancements: climate entities derive modes, ranges, and capabilities from live device settings; enum-based discrete temperature setpoints are supported.

**Bug Fixes**

- Prevent fractional temperatures from being truncated; improve HVAC/fan/swing command payload handling and rollback on failed sends.
- Sensor fallback now treats specific “zero/empty” values as placeholders.
- Legacy “power” entity cleanup is now limited to the correct entity type.

**Improvements**

- MQTT realtime updates are more robust; config flow now shows structured, code-based connection/auth errors and diagnostics include last error details.
- Stronger privacy by consistently redacting sensitive identifiers in logs.

**Tests**

- Expanded coverage for MQTT, config flow errors, redaction, and AC write paths.

## [5.1.0] - 2026-06-22

No release notes were published for this version. Diff: [v5.0.7...v5.1.0](https://github.com/tis24dev/addhOn/compare/v5.0.7...v5.1.0)

## [5.0.7] - 2026-06-22

No release notes were published for this version. Diff: [v5.0.6...v5.0.7](https://github.com/tis24dev/addhOn/compare/v5.0.6...v5.0.7)

## [5.0.6] - 2026-06-21

No release notes were published for this version. Diff: [v5.0.5...v5.0.6](https://github.com/tis24dev/addhOn/compare/v5.0.5...v5.0.6)

## [5.0.5] - 2026-06-21

No release notes were published for this version. Diff: [v5.0.4...v5.0.5](https://github.com/tis24dev/addhOn/compare/v5.0.4...v5.0.5)

## [5.0.4] - 2026-06-20

No release notes were published for this version. Diff: [v5.0.2...v5.0.4](https://github.com/tis24dev/addhOn/compare/v5.0.2...v5.0.4)

## [5.0.2] - 2026-06-19

No release notes were published for this version. Diff: [v5.0.1...v5.0.2](https://github.com/tis24dev/addhOn/compare/v5.0.1...v5.0.2)

## [5.0.1] - 2026-06-19

No release notes were published for this version. Diff: [v5.0.0...v5.0.1](https://github.com/tis24dev/addhOn/compare/v5.0.0...v5.0.1)

## [5.0.0] - 2026-06-19

No release notes were published for this version. Diff: [v4.1.0...v5.0.0](https://github.com/tis24dev/addhOn/compare/v4.1.0...v5.0.0)

## [4.1.0] - 2026-06-19

No release notes were published for this version. Diff: [v4.0.0...v4.1.0](https://github.com/tis24dev/addhOn/compare/v4.0.0...v4.1.0)

## [4.0.0] - 2026-06-19

No release notes were published for this version. Diff: [v3.0.0...v4.0.0](https://github.com/tis24dev/addhOn/compare/v3.0.0...v4.0.0)

## [3.0.0] - 2026-06-17

No release notes were published for this version. Diff: [v2.7.1...v3.0.0](https://github.com/tis24dev/addhOn/compare/v2.7.1...v3.0.0)

## [2.7.1] - 2026-06-16

No release notes were published for this version. Diff: [v2.7.0...v2.7.1](https://github.com/tis24dev/addhOn/compare/v2.7.0...v2.7.1)

## [2.7.0] - 2026-06-16

No release notes were published for this version. Diff: [v2.6.2...v2.7.0](https://github.com/tis24dev/addhOn/compare/v2.6.2...v2.7.0)

## [2.6.2] - 2026-06-16 — pre-release

No release notes were published for this version. Diff: [v2.6.1...v2.6.2](https://github.com/tis24dev/addhOn/compare/v2.6.1...v2.6.2)

## [2.6.1] - 2026-06-15

No release notes were published for this version. Diff: [v2.6.0...v2.6.1](https://github.com/tis24dev/addhOn/compare/v2.6.0...v2.6.1)

## [2.6.0] - 2026-06-14

No release notes were published for this version. Diff: [v2.5.0...v2.6.0](https://github.com/tis24dev/addhOn/compare/v2.5.0...v2.6.0)

## [2.5.0] - 2026-06-14

No release notes were published for this version. Diff: [v2.4.6...v2.5.0](https://github.com/tis24dev/addhOn/compare/v2.4.6...v2.5.0)

## [2.4.6] - 2026-06-13

No release notes were published for this version. Diff: [v2.4.5...v2.4.6](https://github.com/tis24dev/addhOn/compare/v2.4.5...v2.4.6)

## [2.4.5] - 2026-06-13

No release notes were published for this version. Diff: [v2.4.4...v2.4.5](https://github.com/tis24dev/addhOn/compare/v2.4.4...v2.4.5)

## [2.4.4] - 2026-06-13

No release notes were published for this version. Diff: [v2.4.3...v2.4.4](https://github.com/tis24dev/addhOn/compare/v2.4.3...v2.4.4)

## [2.4.3] - 2026-06-13

No release notes were published for this version. Diff: [v2.4.2...v2.4.3](https://github.com/tis24dev/addhOn/compare/v2.4.2...v2.4.3)

## [2.4.2] - 2026-06-13

No release notes were published for this version. Diff: [v2.4.0...v2.4.2](https://github.com/tis24dev/addhOn/compare/v2.4.0...v2.4.2)

## [2.4.0] - 2026-06-13

No release notes were published for this version. Diff: [initial...v2.4.0](https://github.com/tis24dev/addhOn/releases/tag/v2.4.0)

---

## Pre-release history

The section below is the changelog as it was written for v2.0.3, before this project
adopted the current release process. It is kept verbatim, in the language it was written
in, as a historical record.

### v2.0.3 — original notes

#### 🔴 CRITICAL FIXES

##### hon_client.py
- **Rimosso duplicato `run_command_sync()`** (riga ~175-180)
  - La funzione era definita due volte, la seconda sovrascriveva la prima
  - Mantenuta una sola definizione chiara e funzionante

---

#### 🟠 MAJOR FIXES

##### climate.py
- **Semplificato HVACMode enum handling** (righe 83-94)
  - ❌ `mode_str = hvac_mode.value if hasattr(hvac_mode, "value") else str(hvac_mode)`
  - ✅ `mode_str = hvac_mode.value` (HVACMode è StrEnum, .value basta)
  - Rimosso `.lower()` ridondante

- **Usate costanti da const.py per coerenza** (righe 42, 55)
  - ❌ `self._get_attr("machMode", "1")` → ✅ `self._get_attr(AC_ATTR_MODE, "1")`
  - ❌ `self._get_attr("tempSel")` → ✅ `self._get_attr(AC_ATTR_TEMP)`
  - ❌ `self._get_attr("onOffStatus", "0")` → ✅ `self._get_attr(AC_ATTR_ON_OFF, "0")`
  - ❌ `self._get_attr("windSpeed", "0")` → ✅ `self._get_attr(AC_ATTR_FAN_SPEED, "0")`
  - Aggiunto import di tutte le costanti necessarie

- **Fixed fallback target_temperature**
  - ❌ `return 24.0 if val is None` (menzogna al frontend)
  - ✅ `return None` (dato non disponibile)
  - Ora coerente con `current_temperature` che ritorna None

---

#### 🟡 MINOR FIXES

##### select.py
- **Fixed falsy check su programma 0** (righe 65-71)
  - ❌ `code = (self._get_attr(...) or self._get_attr(...) or ...)` 
    - Scarta il valore 0 come falsy
  - ✅ Loop esplicito con check `is not None`
    - Accetta correttamente il programma 0 (Cotone)

##### manifest.json
- **Aggiornato numero versione** da 2.0.2.1 → 2.0.3 (release delle fix)

---

#### 📋 SUMMARY

| File | Tipo Fix | Numero Cambi |
|------|----------|-------------|
| hon_client.py | CRITICAL | 1 |
| climate.py | MAJOR | 4 |
| select.py | MINOR | 1 |
| manifest.json | VERSION | 1 |

**Totale:** 8 fix applicati

---

#### 🧪 Testing Recommendation

Dopo il deploy, verificare:
1. ✅ Climate entity: cambio modalità (OFF/COOL/HEAT/etc.)
2. ✅ Climate entity: lettura temperatura corretta (non 24.0 di default)
3. ✅ Select entity: selezione programma 0 (Cotone)
4. ✅ Sensori: umidità interna registrata correttamente

---

#### 📝 Note Tecniche

- **HVACMode**: Home Assistant usa StrEnum, quindi `.value` torna direttamente la stringa ("cool", "heat", ecc.)
- **Fallback temperature**: Ritornare un valore fittizio è peggio che ritornare None — il frontend vede None come "dato in caricamento"
- **Falsy check in Python**: `or` scarta 0, "", False — usare `is not None` per valori che possono essere 0

---

#### 🔗 Git Info

- **Versione precedente:** 2.0.2.1 (con bug)
- **Versione corrente:** 2.0.3 (fix applicati)
- **Branch:** main
- **Compatibility:** pyhOn >= 0.17.5
