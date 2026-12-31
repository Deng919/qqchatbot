(function() {
	if (!/*[ORIGINS]*/.includes(window.location.origin)) {
		return;
	}
	
	if (window.DHT_LOADED) {
		if (typeof window.DHT_UNLOAD === "function") {
			window.DHT_UNLOAD();
		} else {
			document.getElementById("dht-ctrl-close")?.click();
		}
		if (window.DHT_LOADED) {
			return false;
		}
	}
	
	/*[IMPORTS]*/
	
	if (!DISCORD.isCompatible()) {
		alert("Discord History Tracker is not compatible with this version of Discord.");
		return;
	}
	
	window.DHT_LOADED = true;
	window.DHT_ON_UNLOAD = [];
	
	DISCORD.initialize();
	
	const port = 0; /*[PORT]*/
	const token = "/*[TOKEN]*/";
	STATE.setup(port, token);
	
	let delayedStopRequests = 0;
	let unloaded = false;
	const stopTrackingDelayed = function(callback) {
		delayedStopRequests++;
		
		window.setTimeout(() => {
			if (unloaded) {
				return;
			}
			STATE.setIsTracking(false);
			delayedStopRequests--;
			
			if (callback) {
				callback();
			}
		}, 200); // give the user visual feedback after clicking the button before switching off
	};
	
	let hasJustStarted = false;
	let isSending = false;
	let startRetry = 0;
	
	const onError = function(e) {
		if (unloaded) {
			return;
		}
		console.log(e);
		GUI.setStatus(e.status === "DISCONNECTED" ? "Disconnected" : "Error");
		stopTrackingDelayed(() => isSending = false);
	};
	
	const isNoAction = function(action) {
		return action === null || action === CONSTANTS.AUTOSCROLL_ACTION_NOTHING;
	};
	
	const onTrackingContinued = function(anyNewMessages, hasMoreBefore) {
		if (!STATE.isTracking()) {
			return;
		}
		
		GUI.setStatus("Tracking");
		
		if (hasJustStarted) {
			anyNewMessages = true;
			hasJustStarted = false;
		}
		
		isSending = false;
		
		if (/*[AUTOSCROLL]*/ || SETTINGS.autoscroll) {
			let action = null;
			
			if (!hasMoreBefore) {
				console.debug("[DHT] Reached first message.");
				action = /*[AUTOSCROLL]*/ ? CONSTANTS.AUTOSCROLL_ACTION_PAUSE : SETTINGS.afterFirstMsg;
			}
			if (isNoAction(action) && !anyNewMessages && !/*[THROUGH_KNOWN]*/) {
				console.debug("[DHT] No new messages.");
				action = SETTINGS.afterSavedMsg;
			}
			
			if (isNoAction(action)) {
				DISCORD.loadOlderMessages();
			}
			else {
				GUI.setStatus("Reached End");
				STATE.setIsTracking(false);
			}
		}
	};
	
	let waitUntilSendingFinishedTimer = null;
	
	const onMessagesUpdated = async (server, channel, messages, hasMoreBefore) => {
		if (!STATE.isTracking() || delayedStopRequests > 0) {
			return;
		}

		window.clearInterval(startRetry);
		
		if (isSending) {
			window.clearTimeout(waitUntilSendingFinishedTimer);
			
			waitUntilSendingFinishedTimer = window.setTimeout(() => {
				waitUntilSendingFinishedTimer = null;
				onMessagesUpdated(server, channel, messages, hasMoreBefore);
			}, 100);
			
			return;
		}
		
		isSending = true;
		
		try {
			await STATE.addDiscordChannel(server, channel);
		} catch (e) {
			onError(e);
			return;
		}
		if (unloaded) {
			return;
		}
		
		try {
			if (!messages.length) {
				isSending = false;
				onTrackingContinued(false, hasMoreBefore);
			}
			else {
				const anyNewMessages = await STATE.addDiscordMessages(messages);
				onTrackingContinued(anyNewMessages, hasMoreBefore);
			}
		} catch (e) {
			onError(e);
		}
	};
	
	const starter = DISCORD.setupMessageCallback(onMessagesUpdated);
	
	STATE.onTrackingStateChanged(enabled => {
		if (enabled) {
			GUI.setStatus("Starting");
			GUI.createTrackingStyles();
			hasJustStarted = true;
			
			if (!starter()) {
				let attempts = 40;
				startRetry = window.setInterval(() => {
					if (starter() || --attempts === 0 || !hasJustStarted) {
						window.clearInterval(startRetry);
						if (hasJustStarted && attempts === 0) {
							GUI.setStatus("No Messages");
							STATE.setIsTracking(false);
						}
					}
				}, 250);
			}
		}
		else {
			window.clearInterval(startRetry);
			isSending = false;
			GUI.deleteTrackingStyles();
			DISCORD.stopLoadingOlderMessages();
		}
	});
	
	window.DHT_UNLOAD = () => {
		unloaded = true;
		STATE.setIsTracking(false);
		STATE.disconnect();
		window.clearInterval(startRetry);
		window.clearTimeout(waitUntilSendingFinishedTimer);
		window.DHT_ON_UNLOAD.forEach(dispose => dispose());
		GUI.hideSettings();
		GUI.hideController();
		delete window.DHT_ON_UNLOAD;
		delete window.DHT_LOADED;
		delete window.DHT_UNLOAD;
	};

	GUI.showController();
	STATE.setIsTracking(true);
	return true;
})();
/*[DEBUGGER]*/
