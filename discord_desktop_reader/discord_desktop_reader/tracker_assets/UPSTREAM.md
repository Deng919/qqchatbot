# Discord desktop tracker resources

These renderer resources come from [Discord History Tracker v47.5](https://github.com/chylex/Discord-History-Tracker/tree/4eb7112942312b59a245675052566c2eac084a79/app/Resources/Tracker). The MIT license is included in `LICENSE.md`. The Webpack helper retains its original BetterDiscord notices and its Apache license is included in `LICENSE.BetterDiscord.md`.

The reader bundles these resources with a per-session loopback address and key. It limits activation to Discord origins, can pin the requested channel ID, and starts tracking when the bundle runs. It waits for the first message page and ignores repeat observations before deciding whether to scroll. Replacing or closing the tracker cleans up its observers, timers, controller, and pending requests. The Python receiver writes directly to the reader archive.
