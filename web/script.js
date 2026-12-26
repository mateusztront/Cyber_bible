// Cyber Bible - Frontend Script

let isAdding = true;
const imageElements = [];
let currentReadings = {};
let selectedReadingName = '';
let selectedReadingText = '';

// =============================================================================
// AUDIO NOTIFICATIONS
// =============================================================================

function playNotificationSound(type = 'complete') {
    const audioCtx = new (window.AudioContext || window.webkitAudioContext)();
    const oscillator = audioCtx.createOscillator();
    const gainNode = audioCtx.createGain();

    oscillator.connect(gainNode);
    gainNode.connect(audioCtx.destination);

    if (type === 'complete') {
        // Success sound: two ascending tones
        oscillator.frequency.setValueAtTime(523, audioCtx.currentTime); // C5
        oscillator.frequency.setValueAtTime(659, audioCtx.currentTime + 0.15); // E5
        gainNode.gain.setValueAtTime(0.3, audioCtx.currentTime);
        gainNode.gain.exponentialRampToValueAtTime(0.01, audioCtx.currentTime + 0.3);
        oscillator.start(audioCtx.currentTime);
        oscillator.stop(audioCtx.currentTime + 0.3);
    } else if (type === 'error') {
        // Error sound: low tone
        oscillator.frequency.setValueAtTime(200, audioCtx.currentTime);
        gainNode.gain.setValueAtTime(0.3, audioCtx.currentTime);
        gainNode.gain.exponentialRampToValueAtTime(0.01, audioCtx.currentTime + 0.4);
        oscillator.start(audioCtx.currentTime);
        oscillator.stop(audioCtx.currentTime + 0.4);
    } else if (type === 'attention') {
        // Attention sound: three short beeps
        oscillator.frequency.setValueAtTime(880, audioCtx.currentTime); // A5
        gainNode.gain.setValueAtTime(0.2, audioCtx.currentTime);
        gainNode.gain.setValueAtTime(0, audioCtx.currentTime + 0.1);
        gainNode.gain.setValueAtTime(0.2, audioCtx.currentTime + 0.15);
        gainNode.gain.setValueAtTime(0, audioCtx.currentTime + 0.25);
        gainNode.gain.setValueAtTime(0.2, audioCtx.currentTime + 0.3);
        gainNode.gain.exponentialRampToValueAtTime(0.01, audioCtx.currentTime + 0.4);
        oscillator.start(audioCtx.currentTime);
        oscillator.stop(audioCtx.currentTime + 0.5);
    }
}

// =============================================================================
// 2FA POPUP FUNCTIONS
// =============================================================================

// Poll for 2FA needed flag and show modal
let polling2FA = false;
let modal2FAShown = false;
let pollCount = 0;

async function poll2FANeeded() {
    if (polling2FA || modal2FAShown) return;

    // Check if eel is available
    if (typeof eel === 'undefined' || typeof eel.check_2fa_needed !== 'function') {
        return;
    }

    polling2FA = true;

    try {
        const needed = await eel.check_2fa_needed()();
        pollCount++;

        if (needed && !modal2FAShown) {
            console.log('2FA NEEDED! Showing modal now...');
            show2FAModal();
        }
    } catch (e) {
        // Silently ignore poll errors
    }

    polling2FA = false;
}

function show2FAModal() {
    modal2FAShown = true;
    const modal = document.getElementById('2fa-modal');
    const input = document.getElementById('2fa-code');
    if (modal) {
        modal.style.display = 'flex';
        modal.classList.add('show');
        if (input) {
            input.value = '';
            input.focus();
        }
        console.log('Modal should now be visible');
    } else {
        console.error('Modal element not found!');
        // Fallback to prompt
        const code = prompt('Instagram wymaga kodu 2FA.\nWprowadź 6-cyfrowy kod:');
        if (code && code.trim().length >= 6) {
            eel.submit_2fa_code(code.trim());
        } else {
            eel.submit_2fa_code('');
        }
        modal2FAShown = false;
    }
}

function hide2FAModal() {
    modal2FAShown = false;
    const modal = document.getElementById('2fa-modal');
    if (modal) {
        modal.style.display = 'none';
        modal.classList.remove('show');
    }
}

// 2FA modal event handlers - set up when DOM is ready
document.addEventListener('DOMContentLoaded', function() {
    const submitBtn = document.getElementById('2fa-submit');
    const cancelBtn = document.getElementById('2fa-cancel');
    const codeInput = document.getElementById('2fa-code');

    if (submitBtn) {
        submitBtn.onclick = function() {
            const code = codeInput.value.trim();
            console.log('Submitting 2FA code:', code);
            if (code.length >= 6) {
                eel.submit_2fa_code(code);
                hide2FAModal();
            } else {
                alert('Kod musi mieć co najmniej 6 znaków');
            }
        };
    }

    if (cancelBtn) {
        cancelBtn.onclick = function() {
            console.log('2FA cancelled');
            eel.submit_2fa_code('');
            hide2FAModal();
        };
    }

    if (codeInput) {
        codeInput.onkeypress = function(e) {
            if (e.key === 'Enter') {
                submitBtn.click();
            }
        };
    }

});

// Start polling when page loads
setInterval(poll2FANeeded, 500);

// =============================================================================
// COVER GENERATION FUNCTIONS
// =============================================================================

function showStatus(message, type = 'info', playSound = true) {
    const statusDiv = document.getElementById('cover-status');
    statusDiv.innerHTML = `<div class="status-message ${type}">${message}</div>`;

    // Play notification sound
    if (playSound) {
        if (type === 'success') {
            playNotificationSound('complete');
        } else if (type === 'error') {
            playNotificationSound('error');
        } else if (type === 'warning') {
            playNotificationSound('attention');
        }
    }
}

function showLoading(message) {
    const statusDiv = document.getElementById('cover-status');
    statusDiv.innerHTML = `<div class="status-message info"><span class="spinner"></span>${message}</div>`;
}

function clearStatus() {
    document.getElementById('cover-status').innerHTML = '';
}

// =============================================================================
// READING DISPLAY FUNCTIONS
// =============================================================================

function createReadingTabs(readings) {
    const tabsContainer = document.getElementById('reading-tabs');
    tabsContainer.innerHTML = '';

    const readingNames = Object.keys(readings);

    readingNames.forEach((name, index) => {
        const tab = document.createElement('div');
        tab.className = 'reading-tab';
        tab.textContent = name;
        tab.onclick = () => displayReading(name);
        tabsContainer.appendChild(tab);
    });

    // Show first reading by default
    if (readingNames.length > 0) {
        displayReading(readingNames[0]);
    }
}

async function displayReading(readingName) {
    const thedate = document.getElementById('input_date').value;

    // Update tab active state
    document.querySelectorAll('.reading-tab').forEach(tab => {
        tab.classList.toggle('active', tab.textContent === readingName);
    });

    // Show content area
    document.getElementById('reading-content-area').style.display = 'block';
    document.getElementById('reading-type').textContent = readingName;

    const textarea = document.getElementById('dynamicTextArea');
    textarea.value = 'Loading...';

    try {
        const fullText = await eel.get_full_reading_text(thedate, readingName, firstReadingChoice(), massSet())();

        // Parse reference from first line if present
        const lines = fullText.split('\n');
        let reference = '';
        let textContent = fullText;

        if (lines.length > 0 && lines[0].match(/^[A-Za-z0-9ąćęłńóśźżĄĆĘŁŃÓŚŹŻ\s]+\d/)) {
            reference = lines[0];
            textContent = lines.slice(1).join('\n');
        }

        document.getElementById('reading-reference').textContent = reference;

        // Put text in editable textarea (this will be used as publication caption)
        textarea.value = textContent.trim();

    } catch (error) {
        console.error('Error loading reading:', error);
        textarea.value = 'Error loading reading';
    }
}

// =============================================================================
// SETS OF READINGS (Christmas: Msza Wigilii / w nocy / o świcie / w dzień)
// =============================================================================

let massSetsDate = '';

// Sub-page of the chosen set, or 0 for the day's own (only) set
function massSet() {
    const row = document.getElementById('mass-set-row');
    if (row.hidden || document.getElementById('input_date').value !== massSetsDate) return 0;
    return parseInt(document.getElementById('mass-set').value, 10) || 0;
}

function massSetLabel() {
    if (!massSet()) return '';
    const select = document.getElementById('mass-set');
    const option = select.options[select.selectedIndex];
    return option ? option.dataset.label || '' : '';
}

function hideMassSets() {
    document.getElementById('mass-set-row').hidden = true;
    document.getElementById('mass-set').innerHTML = '';
    massSetsDate = '';
}

async function loadMassSets(thedate) {
    if (thedate === massSetsDate) return;  // keep the user's pick
    hideMassSets();
    let sets = [];
    try {
        sets = await eel.get_mass_sets(thedate)();
    } catch (e) {
        console.warn('Could not check for sets of readings:', e);
    }
    if (!sets || sets.length < 2) return;
    const select = document.getElementById('mass-set');
    sets.forEach(set => {
        const option = document.createElement('option');
        option.value = String(set.page);
        option.dataset.label = set.label;
        option.textContent = set.gospel ? `${set.label} — Ewangelia ${set.gospel}` : set.label;
        select.appendChild(option);
    });
    massSetsDate = thedate;
    document.getElementById('mass-set-row').hidden = false;
}

// Another Mass means other readings: reload them (and their first-reading options)
document.getElementById('mass-set').onchange = () => {
    hideFirstReadingChoice();
    document.getElementById('load-readings-btn').click();
};
document.getElementById('input_date').addEventListener('change', hideMassSets);

// =============================================================================
// ALTERNATIVE FIRST READING (weekday feasts, e.g. 9 Nov: Ez 47 albo 1 Kor 3)
// =============================================================================

// Date the first-reading selector was filled for, so a choice never leaks
// into another day.
let firstReadingOptionsDate = '';

function firstReadingChoice() {
    const row = document.getElementById('first-reading-choice-row');
    const thedate = document.getElementById('input_date').value;
    if (row.hidden || thedate !== firstReadingOptionsDate) return 0;
    return parseInt(document.getElementById('first-reading-choice').value, 10) || 0;
}

function hideFirstReadingChoice() {
    document.getElementById('first-reading-choice-row').hidden = true;
    document.getElementById('first-reading-choice').innerHTML = '';
    firstReadingOptionsDate = '';
}

async function loadFirstReadingOptions(thedate) {
    if (thedate === firstReadingOptionsDate) return;  // keep the user's pick
    hideFirstReadingChoice();
    const options = await eel.get_first_reading_options(thedate, massSet())();
    if (!options || options.length < 2) return;
    const select = document.getElementById('first-reading-choice');
    options.forEach((ref, i) => {
        const option = document.createElement('option');
        option.value = String(i);
        option.textContent = i === 0 ? ref : `albo: ${ref}`;
        select.appendChild(option);
    });
    firstReadingOptionsDate = thedate;
    document.getElementById('first-reading-choice-row').hidden = false;
}

// Switching the first reading reloads the reading tabs / cover list
document.getElementById('first-reading-choice').onchange = () => {
    document.getElementById('load-readings-btn').click();
};
document.getElementById('input_date').addEventListener('change', hideFirstReadingChoice);

// Load readings for cover generation
document.getElementById('load-readings-btn').onclick = async function() {
    const thedate = document.getElementById('input_date').value;

    if (!thedate) {
        showStatus('Please select a date first.', 'warning');
        return;
    }

    showLoading('Loading readings...');

    try {
        // Check if cover already exists
        const coverExists = await eel.check_cover_exists(thedate)();
        if (coverExists) {
            showStatus('Cover already exists for this date. You can regenerate if needed.', 'warning');
            document.getElementById('cover-preview').src = `/${thedate}/mateusztront.jpg?t=${Date.now()}`;
            document.getElementById('cover-preview').style.display = 'block';
        }

        refreshCoverHistory(thedate);
        await loadMassSets(thedate);
        await loadFirstReadingOptions(thedate);
        currentReadings = await eel.get_readings_for_cover(thedate, firstReadingChoice(), massSet())();
        if (massSetLabel()) {
            showStatus(`Readings loaded: ${massSetLabel()}. Pick another Mass above to change them.`, 'info', false);
        }

        const select = document.getElementById('reading-select');
        select.innerHTML = '<option value="">-- Select a reading --</option>';

        for (const [name, preview] of Object.entries(currentReadings)) {
            const option = document.createElement('option');
            option.value = name;
            option.textContent = `${name}: ${preview.substring(0, 60)}...`;
            select.appendChild(option);
        }

        select.disabled = false;
        document.getElementById('generate-prompt-btn').disabled = false;
        document.getElementById('generate-variations-btn').disabled = false;

        // Create reading tabs and display first reading
        createReadingTabs(currentReadings);

        if (!coverExists) {
            showStatus('Readings loaded. Select one to generate cover prompt.', 'success');
        }

    } catch (error) {
        console.error('Error loading readings:', error);
        // Python errors arrive as the error text itself, lost connections as Error objects
        const detail = (error && (error.message || error.errorText)) || String(error || '');
        showStatus('Could not load readings: ' + (detail || 'unknown error'), 'error');
    }
};

// Reset all state for a new date
function resetForNewDate() {
    // Clear state variables
    currentReadings = {};
    selectedReadingName = '';
    selectedReadingText = '';
    currentGridData = null;
    isAdding = true;

    // Remove generated images
    imageElements.forEach(element => element.remove());
    imageElements.length = 0;

    // Clear reading select dropdown
    const select = document.getElementById('reading-select');
    select.innerHTML = '<option value="">-- Load readings first --</option>';
    select.disabled = true;

    // Clear reading tabs
    const tabContainer = document.querySelector('.reading-tabs');
    if (tabContainer) tabContainer.innerHTML = '';

    // Clear textarea
    document.getElementById('dynamicTextArea').value = '';

    // Clear and hide cover preview
    const coverPreview = document.getElementById('cover-preview');
    coverPreview.src = '';
    coverPreview.style.display = 'none';

    // Hide grid preview
    document.getElementById('grid-preview-container').style.display = 'none';
    document.getElementById('grid-image').src = '';

    // Clear prompt textarea
    document.getElementById('midjourney-prompt').value = '';

    // Disable buttons until readings loaded
    document.getElementById('generate-prompt-btn').disabled = true;
    document.getElementById('generate-variations-btn').disabled = true;
    document.getElementById('generate-cover-btn').disabled = true;

    // Hide prompt variations container
    const variationsContainer = document.getElementById('prompt-variations-container');
    if (variationsContainer) variationsContainer.style.display = 'none';

    hideMassSets();
    hideFirstReadingChoice();
    refreshCoverHistory();

    showStatus('Reset complete. Select a new date and load readings.', 'info');
}

document.getElementById('reset-btn').onclick = resetForNewDate;

function shiftDate(days) {
    const input = document.getElementById('input_date');
    const current = input.value ? new Date(input.value) : new Date();
    current.setDate(current.getDate() + days);
    input.value = current.toISOString().slice(0, 10);
    hideMassSets();
    hideFirstReadingChoice();
    refreshCoverHistory();
    refreshPublishReport();
}
document.getElementById('prev-date-btn').onclick = () => shiftDate(-1);
document.getElementById('next-date-btn').onclick = () => shiftDate(1);

// Handle reading selection - load English text into prompt
document.getElementById('reading-select').onchange = async function() {
    selectedReadingName = this.value;

    if (!selectedReadingName) {
        selectedReadingText = '';
        return;
    }

    const thedate = document.getElementById('input_date').value;
    showLoading('Loading English reading from Bible API...');

    try {
        // Get Polish reading for display
        selectedReadingText = await eel.get_full_reading_text(thedate, selectedReadingName, firstReadingChoice(), massSet())();

        // Get English reading text using Bible API (based on Polish reference)
        const englishText = await eel.get_english_reading_text(thedate, selectedReadingName, firstReadingChoice(), massSet())();

        if (englishText && !englishText.startsWith('Error') && !englishText.startsWith('Could not')) {
            // The Bible text can contain words Midjourney refuses (8 Dec, Lk 1:27:
            // "to a virgin"), so swap those right away and say so
            let promptText = englishText + ' --ar 1:1';
            let note = '';
            try {
                const check = await eel.check_cover_prompt(promptText)();
                if (check.risky && check.risky.length) {
                    const fixed = check.risky.filter(w => !new RegExp(`\\b${w}\\b`, 'i').test(check.suggestion));
                    const left = check.risky.filter(w => !fixed.includes(w));
                    promptText = check.suggestion;
                    if (fixed.length) note += ` Replaced ${fixed.map(w => `"${w}"`).join(', ')}, which Midjourney often refuses.`;
                    if (left.length) note += ` Reword ${left.map(w => `"${w}"`).join(', ')}: Midjourney often refuses it.`;
                }
            } catch (e) { /* the check is only a help */ }
            document.getElementById('midjourney-prompt').value = promptText;
            document.getElementById('generate-cover-btn').disabled = false;
            showStatus(`Selected: ${selectedReadingName} - English text loaded for editing.${note}`, note ? 'warning' : 'success');
        } else {
            document.getElementById('midjourney-prompt').value = '';
            showStatus(`${selectedReadingName}: ${englishText}`, 'warning');
        }
    } catch (error) {
        console.error('Error getting reading text:', error);
        showStatus('Error loading reading text', 'error');
    }
};

// Generate single prompt
document.getElementById('generate-prompt-btn').onclick = async function() {
    if (!selectedReadingName || !selectedReadingText) {
        showStatus('Please select a reading first.', 'warning');
        return;
    }

    showLoading('Generating prompt with AI...');
    document.getElementById('prompt-variations-container').style.display = 'none';

    try {
        const prompt = await eel.generate_cover_prompt(selectedReadingText, selectedReadingName)();

        document.getElementById('midjourney-prompt').value = prompt;
        document.getElementById('generate-cover-btn').disabled = false;

        showStatus('Prompt generated! Edit if needed, then click Generate Cover.', 'success');

    } catch (error) {
        console.error('Error generating prompt:', error);
        showStatus('Error generating prompt. Check console for details.', 'error');
    }
};

// Generate multiple prompt variations
document.getElementById('generate-variations-btn').onclick = async function() {
    if (!selectedReadingName || !selectedReadingText) {
        showStatus('Please select a reading first.', 'warning');
        return;
    }

    showLoading('Generating 3 prompt variations with AI...');

    try {
        const variations = await eel.generate_cover_prompt_variations(selectedReadingText, selectedReadingName, 3)();

        const container = document.getElementById('prompt-variations-container');
        container.innerHTML = '<p><strong>Click a variation to use it:</strong></p>';
        container.style.display = 'flex';

        variations.forEach((prompt, index) => {
            const div = document.createElement('div');
            div.className = 'prompt-variation';
            div.textContent = `${index + 1}. ${prompt}`;
            div.onclick = function() {
                // Remove selected class from all
                container.querySelectorAll('.prompt-variation').forEach(el => el.classList.remove('selected'));
                // Add to this one
                div.classList.add('selected');
                // Set the prompt
                document.getElementById('midjourney-prompt').value = prompt;
                document.getElementById('generate-cover-btn').disabled = false;
            };
            container.appendChild(div);
        });

        showStatus('Click a variation to use it, or edit directly.', 'success');

    } catch (error) {
        console.error('Error generating variations:', error);
        showStatus('Error generating variations. Check console for details.', 'error');
    }
};

// Grid selection state
let currentGridData = null;

// Generate cover grid (shows 4 images for selection)
// Midjourney refuses some words (e.g. "virgin") with a notice only visible in
// Discord, so warn before sending. Returns the prompt to send, or null to stop.
async function reviewPromptForMidjourney(prompt) {
    let check;
    try {
        check = await eel.check_cover_prompt(prompt)();
    } catch (e) {
        return prompt;  // the check is only a help; never block on it
    }
    if (!check.risky || !check.risky.length) return prompt;

    const words = check.risky.map(w => `"${w}"`).join(', ');
    const canFix = check.suggestion && check.suggestion !== prompt;
    if (canFix) {
        if (confirm(`Midjourney often refuses ${words}.\n\nOK = send it with safer words:\n${check.suggestion}\n\nCancel = keep my prompt`)) {
            document.getElementById('midjourney-prompt').value = check.suggestion;
            return check.suggestion;
        }
        return confirm('Send your prompt unchanged? Midjourney may refuse it.') ? prompt : null;
    }
    return confirm(`Midjourney often refuses ${words}. Rewording it is safer.\n\nSend anyway?`) ? prompt : null;
}

document.getElementById('generate-cover-btn').onclick = async function() {
    const thedate = document.getElementById('input_date').value;
    let prompt = document.getElementById('midjourney-prompt').value.trim();

    if (!thedate) {
        showStatus('Please select a date first.', 'warning');
        return;
    }

    if (!prompt) {
        showStatus('Please generate or enter a prompt first.', 'warning');
        return;
    }

    prompt = await reviewPromptForMidjourney(prompt);
    if (!prompt) {
        showStatus('Not sent. Edit the prompt and try again.', 'info');
        return;
    }

    // Disable button during generation
    this.disabled = true;
    showLoading('Generating 4 image options via Midjourney... This may take 1-2 minutes.');

    // Hide previous results
    document.getElementById('grid-preview-container').style.display = 'none';
    document.getElementById('cover-preview').style.display = 'none';

    try {
        const result = await eel.generate_cover_grid(thedate, prompt, selectedReadingName)();

        if (result.error) {
            showStatus('Error: ' + result.error, 'error');
            this.disabled = false;
            return;
        }

        showGrid(thedate, result);
        refreshCoverHistory(thedate);

        showStatus('Click on the image (1-4) you want to use as cover.', 'success');
        this.disabled = false;

    } catch (error) {
        console.error('Error generating grid:', error);
        showStatus('Error generating grid. Check console for details.', 'error');
        this.disabled = false;
    }
};

// Handle grid quadrant clicks
document.querySelectorAll('.grid-quadrant').forEach(quadrant => {
    quadrant.onclick = async function() {
        if (!currentGridData) {
            showStatus('No grid data. Generate a grid first.', 'warning');
            return;
        }

        const variant = this.dataset.variant;
        const customId = currentGridData.buttons[variant];

        if (!customId) {
            showStatus('Button data not found for ' + variant, 'error');
            return;
        }

        showLoading('Upscaling selected image...');

        try {
            const result = await eel.upscale_cover(
                currentGridData.thedate,
                currentGridData.messageId,
                customId
            )();

            if (result.startsWith('Error:')) {
                showStatus(result, 'error');
                return;
            }

            // Hide grid, show final cover
            document.getElementById('grid-preview-container').style.display = 'none';
            showCoverPreview(result);

            showStatus('Cover image saved! Vary it or pick another below.', 'success');
            refreshCoverHistory(currentGridData.thedate);
            currentGridData = null;

        } catch (error) {
            console.error('Error upscaling:', error);
            showStatus('Error upscaling. Check console for details.', 'error');
        }
    };
});


// =============================================================================
// COVER HISTORY (every grid and image made for the selected day)
// =============================================================================

let coverHistoryBusy = false;

function escapeHtml(text) {
    const div = document.createElement('div');
    div.textContent = text == null ? '' : String(text);
    return div.innerHTML;
}

// Show a grid (new, varied, or reopened from the history) for picking 1-4
function showGrid(thedate, grid) {
    currentGridData = {
        messageId: grid.message_id,
        buttons: grid.buttons || {},
        thedate: thedate,
        gridId: grid.grid_id
    };
    document.getElementById('grid-image').src = grid.grid_url;
    const container = document.getElementById('grid-preview-container');
    container.style.display = 'block';
    container.scrollIntoView({ behavior: 'smooth', block: 'center' });
}

function showCoverPreview(path) {
    const preview = document.getElementById('cover-preview');
    preview.src = path + '?t=' + Date.now();
    preview.style.display = 'block';
}

function historyLabel(item) {
    if (item.type === 'grid') {
        const origin = item.source === 'prompt'
            ? 'new prompt'
            : `Vary ${item.source} of #${item.parent}`;
        const picked = Object.entries(item.picked || {})
            .map(([variant, id]) => `${variant}→#${id}`).join(', ');
        return `<strong>#${item.id} · grid</strong>${escapeHtml(origin)}` +
               (picked ? `<br>picked: ${escapeHtml(picked)}` : '');
    }
    const origin = item.variant === 'upload'
        ? 'uploaded'
        : `${escapeHtml(item.variant)} from grid #${item.grid}`;
    return `<strong>#${item.id}</strong>${origin}` +
           (item.reading ? `<br>${escapeHtml(item.reading)}` : '');
}

function setHistoryButtonsDisabled(disabled) {
    document.querySelectorAll('#cover-history-list button').forEach(b => { b.disabled = disabled; });
}

async function refreshCoverHistory(thedate) {
    thedate = thedate || document.getElementById('input_date').value;
    const box = document.getElementById('cover-history');
    const list = document.getElementById('cover-history-list');
    if (!thedate) { box.hidden = true; return; }

    let history;
    try {
        history = await eel.get_cover_history(thedate)();
    } catch (e) {
        console.warn('Could not load cover history:', e);
        return;
    }
    if (thedate !== document.getElementById('input_date').value) return;  // date changed meanwhile

    const items = (history && history.items) || [];
    list.innerHTML = '';
    box.hidden = items.length === 0;

    items.forEach(item => {
        const card = document.createElement('div');
        card.className = 'history-card' + (item.type === 'image' && item.id === history.cover ? ' is-cover' : '');
        card.title = item.prompt || '';

        const img = document.createElement('img');
        img.loading = 'lazy';
        img.src = item.url;
        img.alt = `#${item.id}`;
        img.onclick = () => window.open(item.url, '_blank');
        card.appendChild(img);

        const label = document.createElement('div');
        label.className = 'history-label';
        label.innerHTML = historyLabel(item) +
            (item.type === 'image' && item.id === history.cover ? '<span class="history-badge">cover</span>' : '');
        card.appendChild(label);

        const actions = document.createElement('div');
        actions.className = 'history-actions';
        const addButton = (text, handler, secondary = true, enabled = true) => {
            const b = document.createElement('button');
            b.textContent = text;
            if (secondary) b.className = 'secondary';
            b.disabled = coverHistoryBusy || !enabled;
            b.onclick = handler;
            actions.appendChild(b);
        };

        if (item.type === 'grid') {
            addButton('Pick from this grid', () => {
                showGrid(thedate, {
                    grid_id: item.id, grid_url: item.url,
                    message_id: item.message_id, buttons: item.buttons
                });
                showStatus(`Grid #${item.id}: click the image (1-4) to upscale.`, 'info', false);
            });
        } else {
            if (item.id !== history.cover) {
                addButton('Use as cover', () => useHistoryCover(thedate, item.id), false);
            }
            const canVary = item.can_vary || {};
            addButton('Vary subtle', () => varyHistoryImage(thedate, item.id, 'subtle'), true, canVary.subtle);
            addButton('Vary strong', () => varyHistoryImage(thedate, item.id, 'strong'), true, canVary.strong);
        }
        card.appendChild(actions);
        list.appendChild(card);
    });
}

async function useHistoryCover(thedate, imageId) {
    const result = await eel.use_history_cover(thedate, imageId)();
    if (result.startsWith('Error:')) {
        showStatus(result, 'error');
        return;
    }
    showCoverPreview(result);
    showStatus(`#${imageId} is now the cover. Publish will use it.`, 'success');
    refreshCoverHistory(thedate);
}

async function varyHistoryImage(thedate, imageId, strength) {
    if (coverHistoryBusy) return;
    coverHistoryBusy = true;
    setHistoryButtonsDisabled(true);
    showLoading(`Vary (${strength}) of #${imageId} via Midjourney… this may take 1-2 minutes.`);
    try {
        const result = await eel.vary_cover(thedate, imageId, strength)();
        if (result.error) {
            showStatus('Error: ' + result.error, 'error');
            return;
        }
        showGrid(thedate, result);
        showStatus(`Grid #${result.grid_id} (Vary ${strength} of #${imageId}): click the image (1-4) you want.`, 'success');
    } catch (error) {
        console.error('Error varying:', error);
        showStatus('Error varying: ' + ((error && error.message) || error), 'error');
    } finally {
        coverHistoryBusy = false;
        refreshCoverHistory(thedate);
    }
}

document.getElementById('input_date').addEventListener('change', () => refreshCoverHistory());

// Upload a cover from this device. Shrunk to at most 2048 px as a JPEG first,
// so a 4096 px Midjourney image doesn't have to travel over a phone connection.
function imageFileToDataUrl(file, maxSide = 2048) {
    return new Promise((resolve, reject) => {
        const url = URL.createObjectURL(file);
        const img = new Image();
        img.onload = () => {
            const scale = Math.min(1, maxSide / Math.max(img.naturalWidth, img.naturalHeight));
            const canvas = document.createElement('canvas');
            canvas.width = Math.round(img.naturalWidth * scale);
            canvas.height = Math.round(img.naturalHeight * scale);
            canvas.getContext('2d').drawImage(img, 0, 0, canvas.width, canvas.height);
            URL.revokeObjectURL(url);
            resolve(canvas.toDataURL('image/jpeg', 0.92));
        };
        img.onerror = () => { URL.revokeObjectURL(url); reject(new Error('this file is not an image the browser can open')); };
        img.src = url;
    });
}

document.getElementById('upload-cover-btn').onclick = () => {
    if (!document.getElementById('input_date').value) {
        showStatus('Please select a date first.', 'warning');
        return;
    }
    document.getElementById('upload-cover-input').click();
};

document.getElementById('upload-cover-input').onchange = async function() {
    const file = this.files && this.files[0];
    this.value = '';  // picking the same file again still triggers a change
    if (!file) return;
    const thedate = document.getElementById('input_date').value;
    showLoading(`Uploading ${file.name}…`);
    try {
        const dataUrl = await imageFileToDataUrl(file);
        const result = await eel.upload_cover(thedate, dataUrl, selectedReadingName || '')();
        if (result.startsWith('Error:')) {
            showStatus(result, 'error');
            return;
        }
        showCoverPreview(result);
        showStatus(`Cover uploaded for ${thedate}` +
                   (selectedReadingName ? ` (${selectedReadingName})` : '') + '. Publish will use it.', 'success');
        refreshCoverHistory(thedate);
    } catch (error) {
        showStatus('Upload failed: ' + ((error && error.message) || error), 'error');
    }
};
document.addEventListener('DOMContentLoaded', () => setTimeout(() => refreshCoverHistory(), 0));

// =============================================================================
// EXISTING FUNCTIONS
// =============================================================================

// Create post button
document.querySelector(".posts").onclick = async function() {
    const thedate = document.getElementById('input_date').value;

    console.log('Creating post for:', thedate);

    try {
        const box = await eel.draw_post(thedate, firstReadingChoice(), massSet())();
        console.log('Generated files:', box);

        const container = document.getElementById('images-container');

        if (isAdding) {
            for (let i = 1; i < box.length; i++) {
                const imageElement = document.createElement('img');
                imageElement.src = box[0] + box[i];
                imageElement.width = 400;
                imageElement.height = 400;
                imageElement.alt = box[i];
                container.appendChild(imageElement);
                imageElements.push(imageElement);
            }
            playNotificationSound('complete');
        } else {
            // Remove all previously added elements
            imageElements.forEach(element => element.remove());
            imageElements.length = 0;
        }
        isAdding = !isAdding;
    } catch (error) {
        console.error('Error creating post:', error);
        playNotificationSound('error');
        alert('Error creating post. Check console for details.');
    }
}

// Publish button
function showPublishStatus(message, type) {
    const status = document.getElementById('publish-status');
    status.innerHTML = '';
    const div = document.createElement('div');
    div.className = `status-message ${type}`;
    div.textContent = message;
    status.appendChild(div);
}

function formatPublishedAt(iso) {
    const date = new Date(iso);
    return isNaN(date) ? iso : date.toLocaleString();
}

// The server keeps publishing when the page loses its connection; ask it how
// the publish with this id ended (it answers once the publish is done).
async function waitForPublishResult(requestId) {
    const deadline = Date.now() + 15 * 60 * 1000;
    while (Date.now() < deadline) {
        try {
            const result = await eel.get_publish_result(requestId)();
            if (result.state === 'done') return result.message;
            if (result.state === 'unknown') {
                return 'The server never got this publish request (or restarted since). ' +
                    'Tap Publish again; you will be asked first if this date was already posted.';
            }
        } catch (error) {
            // Still offline; the next try reconnects
        }
        await new Promise(resolve => setTimeout(resolve, 3000));
    }
    throw new Error('No result from the server after 15 minutes. Check Instagram, Facebook and X before publishing again.');
}

// =============================================================================
// PUBLISH PLATFORMS (Instagram / Facebook / X checkboxes)
// =============================================================================

const PLATFORM_LABELS = { instagram: 'Instagram', facebook: 'Facebook', x: 'X' };
const PLATFORMS_STORAGE_KEY = 'cyberbible.publishPlatforms';

function platformCheckboxes() {
    return Array.from(document.querySelectorAll('#publish-platforms input[type=checkbox]'));
}

function selectedPlatforms() {
    return platformCheckboxes().filter(cb => cb.checked && !cb.disabled).map(cb => cb.value);
}

function listPlatforms(platforms) {
    const names = platforms.map(p => PLATFORM_LABELS[p] || p);
    return names.length > 1 ? names.slice(0, -1).join(', ') + ' and ' + names[names.length - 1] : names[0];
}

// Saved as {selected, available}: a platform that becomes available later
// (keys added to .env) starts ticked, instead of staying unticked because it
// wasn't ticked back when it couldn't be.
function savePlatformSelection() {
    try {
        const available = platformCheckboxes().filter(cb => !cb.disabled).map(cb => cb.value);
        localStorage.setItem(PLATFORMS_STORAGE_KEY, JSON.stringify({ selected: selectedPlatforms(), available }));
    } catch (e) { /* storage unavailable: the choice just isn't remembered */ }
}

async function initPublishPlatforms() {
    let saved = null;
    try {
        saved = JSON.parse(localStorage.getItem(PLATFORMS_STORAGE_KEY) || 'null');
    } catch (e) { /* no saved choice */ }

    let available = { instagram: true, facebook: false, x: false };
    try {
        available = await eel.get_publish_platforms()();
    } catch (e) {
        console.warn('Could not check which platforms are set up:', e);
    }
    // Older saves were a plain list of ticked platforms
    const savedSelected = Array.isArray(saved) ? saved : (saved && saved.selected);
    const savedAvailable = (saved && !Array.isArray(saved) && saved.available) || null;

    platformCheckboxes().forEach(cb => {
        const ok = Boolean(available[cb.value]);
        cb.disabled = !ok;
        const label = cb.parentElement;
        label.classList.toggle('unavailable', !ok);
        // Phones show no tooltips, so say it next to the box
        let note = label.querySelector('.platform-note');
        if (!ok && !note) {
            note = document.createElement('span');
            note.className = 'platform-note';
            note.textContent = ' (not set up)';
            label.appendChild(note);
        } else if (ok && note) {
            note.remove();
        }
        const newlyAvailable = ok && Array.isArray(savedAvailable) && !savedAvailable.includes(cb.value);
        cb.checked = ok && (!Array.isArray(savedSelected) || savedSelected.includes(cb.value) || newlyAvailable);
        cb.onchange = savePlatformSelection;
    });
    savePlatformSelection();
}

function formatReportTime(iso) {
    const d = new Date(iso);
    if (isNaN(d)) return iso || '';
    return d.toLocaleString('pl-PL', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
}

// Per platform for the selected date: published (with a link) or the last failure
async function refreshPublishReport(thedate) {
    thedate = thedate || document.getElementById('input_date').value;
    const box = document.getElementById('publish-report');
    if (!thedate) { box.innerHTML = ''; return; }
    let report;
    try {
        report = await eel.get_publish_report(thedate)();
    } catch (e) {
        return;
    }
    if (thedate !== document.getElementById('input_date').value) return;
    box.innerHTML = '';
    ['instagram', 'facebook', 'x'].forEach(platform => {
        const entry = report[platform];
        if (!entry) return;
        const line = document.createElement('div');
        const attempt = entry.last_attempt;
        if (entry.published_at) {
            line.className = 'ok';
            line.textContent = `✓ ${PLATFORM_LABELS[platform]}: published ${formatReportTime(entry.published_at)}` +
                (entry.mass_set ? ` (${entry.mass_set})` : '');
            if (entry.url) {
                const a = document.createElement('a');
                a.href = entry.url;
                a.target = '_blank';
                a.rel = 'noopener';
                a.textContent = ' · open';
                line.appendChild(a);
            }
            if (attempt && !attempt.ok) {
                line.appendChild(document.createTextNode(
                    ` (last retry ${formatReportTime(attempt.at)} failed: ${attempt.error})`));
            }
        } else if (attempt && !attempt.ok) {
            line.className = 'failed';
            line.textContent = `✗ ${PLATFORM_LABELS[platform]}: failed ${formatReportTime(attempt.at)} — ${attempt.error}`;
        } else {
            return;
        }
        box.appendChild(line);
    });
}

document.getElementById('check-facebook-btn').onclick = async function() {
    this.disabled = true;
    showPublishStatus('Checking Facebook… nothing will be posted.', 'info');
    try {
        const result = await eel.check_facebook()();
        const lines = result.steps.map(s => `${s.ok ? '✓' : '✗'} ${s.name}: ${s.detail}`).join('\n');
        showPublishStatus((result.ok ? 'Facebook is set up:\n' : 'Facebook problem:\n') + lines,
                          result.ok ? 'success' : 'error');
    } catch (error) {
        showPublishStatus('Facebook check failed: ' + ((error && error.message) || error), 'error');
    } finally {
        this.disabled = false;
    }
};

document.getElementById('input_date').addEventListener('change', () => refreshPublishReport());
document.addEventListener('DOMContentLoaded', () => setTimeout(() => refreshPublishReport(), 0));

document.addEventListener('DOMContentLoaded', initPublishPlatforms);

// Which Polish reading tab is open: its text is the caption that gets posted
function captionReadingName() {
    const active = document.querySelector('.reading-tab.active');
    return active ? active.textContent.trim() : '';
}

// Checks before posting. Missing graphics stop the publish; a cover made from
// a different reading than the caption asks for confirmation. Returns true to go on.
async function checkPostBeforePublish(thedate) {
    const check = await eel.get_publish_check(thedate)();

    const missing = [];
    if (!check.cover) missing.push('• no cover image — generate one, or pick one under "Images for this day"');
    if (!check.reading_images) missing.push('• no reading graphics — tap Create post');
    if (missing.length) {
        showPublishStatus(`Can't publish ${thedate} yet:\n` + missing.join('\n'), 'error');
        playNotificationSound('error');
        return false;
    }

    // The cover's own reading is recorded when it's generated; for older
    // covers fall back to the reading chosen in the cover dropdown.
    const coverReading = check.cover_reading || selectedReadingName;
    const captionReading = captionReadingName();
    const source = check.cover_reading ? 'The cover was made from' : 'The cover dropdown is set to';

    let warning = '';
    if (!captionReading) {
        warning = 'No reading is open in the Polish tabs, so the caption may be empty ' +
                  'and I can\'t check it matches the cover. Tap Load Readings first.';
    } else if (!coverReading) {
        warning = `I can't tell which reading the cover was made from (it was made before this check existed ` +
                  `and no reading is chosen in the cover dropdown).\nCaption: ${captionReading}.`;
    } else if (coverReading !== captionReading) {
        warning = `${source} ${coverReading},\nbut the caption (Polish tab) is ${captionReading}.`;
    }
    if (warning && !confirm(warning + '\n\nPublish anyway?')) {
        showPublishStatus('Not published. ' + warning.replace(/\n/g, ' '), 'warning');
        return false;
    }
    return true;
}

document.querySelector(".publish").onclick = async function() {
    const button = this;
    const thedate = document.getElementById('input_date').value;
    const captionElement = document.getElementById('dynamicTextArea');
    const cap = captionElement ? captionElement.value : '';

    let platforms = selectedPlatforms();
    if (!platforms.length) {
        showPublishStatus('Tick at least one platform to publish to.', 'warning');
        return;
    }

    button.disabled = true;
    try {
        if (!(await checkPostBeforePublish(thedate))) return;

        // No platform has an undo, so publishing a date twice needs a yes
        const report = await eel.get_publish_report(thedate)();
        const status = {};
        Object.entries(report).forEach(([p, entry]) => { if (entry.published_at) status[p] = entry.published_at; });
        const already = platforms.filter(p => status[p]);
        let force = false;
        if (already.length) {
            // On days with several Masses, say which one went out and which one this is
            const current = massSetLabel();
            const when = already.map(p => `${PLATFORM_LABELS[p]}: ${formatPublishedAt(status[p])}` +
                (report[p].mass_set ? ` (${report[p].mass_set})` : '')).join('\n');
            const thisPost = current ? `\n\nThis post: ${current}` : '';
            const otherMass = current && already.every(p => report[p].mass_set && report[p].mass_set !== current);
            if (already.length === platforms.length) {
                if (!confirm(`The post for ${thedate} was already published:\n${when}${thisPost}\n\n` +
                             (otherMass ? 'Publish this one too?' : 'Publish it again?'))) {
                    showPublishStatus('Not published again.', 'info');
                    return;
                }
                force = true;
            } else {
                const rest = platforms.filter(p => !status[p]);
                force = confirm(
                    `The post for ${thedate} was already published:\n${when}${thisPost}\n\n` +
                    `OK = publish there again too\nCancel = publish only to ${listPlatforms(rest)}`
                );
                if (!force) platforms = rest;
            }
        }

        showPublishStatus(`Publishing to ${listPlatforms(platforms)}… keep this page open until it finishes.`, 'info');
        const requestId = Date.now().toString(36) + Math.random().toString(36).slice(2);
        let publish_answer;
        try {
            publish_answer = await eel.publish(thedate, cap, force, requestId, platforms, massSetLabel())();
        } catch (error) {
            console.warn('Publish reply lost:', error);
            showPublishStatus('Connection lost while publishing. Checking the result on the server…', 'warning');
            publish_answer = await waitForPublishResult(requestId);
        }

        const ok = !publish_answer;
        // With several platforms the answer has one "Platform: result" line each
        const partial = !ok && platforms.length > 1 && /: published$/m.test(publish_answer);
        showPublishStatus(
            ok ? `Published to ${listPlatforms(platforms)}!`
               : (partial ? 'Published only partly:\n' : 'Publication failed:\n') + publish_answer,
            ok ? 'success' : (partial ? 'warning' : 'error')
        );
        playNotificationSound(ok ? 'complete' : 'error');
        refreshPublishReport(thedate);
    } catch (error) {
        console.error('Error publishing:', error);
        showPublishStatus('Error publishing: ' + (error.errorText || error.message || error), 'error');
        playNotificationSound('error');
    } finally {
        button.disabled = false;
    }
}

// Set default date to today
document.addEventListener('DOMContentLoaded', function() {
    const d = new Date();
    const date_text = d.toLocaleDateString('en-CA');
    document.getElementById("input_date").value = date_text;
});
