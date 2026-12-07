const express = require('express');
const crypto = require('crypto');
const cors = require('cors');
const fs = require('fs');
const path = require('path');

const app = express();
app.use(express.json());
app.use(cors());

const API_SECRET = process.env.KEY_API_SECRET || 'CHINRITHY_SECRET_2026';
// Example: https://your-project-default-rtdb.firebaseio.com
const FIREBASE_DB_URL = (process.env.FIREBASE_DB_URL || '').replace(/\/+$/, '');
const FIREBASE_AUTH = process.env.FIREBASE_DB_SECRET || '';

const DB_PATH = path.join(__dirname, 'generated_keys_db.json');
const HTML_PATH = path.join(__dirname, 'index.html');

function readLocalKeys() {
    if (!fs.existsSync(DB_PATH)) return [];
    try { return JSON.parse(fs.readFileSync(DB_PATH, 'utf8')); } catch { return []; }
}

function saveLocalKeys(list) {
    fs.writeFileSync(DB_PATH, JSON.stringify(list, null, 2), 'utf8');
}

function getFirebaseUrl(nodePath = 'generated_keys') {
    const base = `${FIREBASE_DB_URL}/${nodePath}.json`;
    return FIREBASE_AUTH ? `${base}?auth=${encodeURIComponent(FIREBASE_AUTH)}` : base;
}

async function readKeys() {
    if (!FIREBASE_DB_URL) {
        return readLocalKeys();
    }
    try {
        const res = await fetch(getFirebaseUrl('generated_keys'));
        if (!res.ok) throw new Error(`Firebase read failed: ${res.status}`);
        const raw = await res.json();
        if (!raw) return [];
        const arr = Array.isArray(raw) ? raw.filter(Boolean) : Object.values(raw).filter(Boolean);
        arr.sort((a, b) => new Date(b.created_at || 0) - new Date(a.created_at || 0));
        return arr;
    } catch (err) {
        console.error('⚠️ Firebase read error, fallback to local JSON:', err.message);
        return readLocalKeys();
    }
}

async function upsertKey(record) {
    saveLocalKeys([record, ...readLocalKeys().filter(k => k.key !== record.key)]);
    if (!FIREBASE_DB_URL) return;
    const safeId = encodeURIComponent(record.key);
    const res = await fetch(getFirebaseUrl(`generated_keys/${safeId}`), {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(record)
    });
    if (!res.ok) {
        throw new Error(`Firebase write failed: ${res.status}`);
    }
}

async function deleteKeyByCode(keyCode) {
    saveLocalKeys(readLocalKeys().filter(k => k.key !== keyCode));
    if (!FIREBASE_DB_URL) return;
    const safeId = encodeURIComponent(keyCode);
    await fetch(getFirebaseUrl(`generated_keys/${safeId}`), { method: 'DELETE' });
}

// Serve index.html directly from root directory
app.get('/', (req, res) => {
    res.sendFile(HTML_PATH);
});

// Check database connection status
app.get('/api/db-status', (req, res) => {
    res.json({
        connected: Boolean(FIREBASE_DB_URL),
        storage: FIREBASE_DB_URL ? 'Firebase Realtime Database' : 'Local JSON (generated_keys_db.json)'
    });
});

// បង្កើត Key កំណត់ថ្ងៃ (7, 15, 30 ថ្ងៃ) ហើយរក្សាទុកក្នុង Database
app.post('/api/generate-key', async (req, res) => {
    try {
        const { clientName, days } = req.body;
        const validDays = [7, 15, 30].includes(Number(days)) ? Number(days) : 7;
        const rand = crypto.randomBytes(6).toString('hex').toUpperCase();
        const keyCode = `SR-${validDays}D-${rand}`;

        const now = new Date();
        const expiresAt = new Date(now.getTime() + validDays * 24 * 60 * 60 * 1000);

        const record = {
            owner: 'Chin Rithy',
            client: (clientName || 'Customer').trim(),
            key: keyCode,
            days: validDays,
            created_at: now.toISOString(),
            expires_at: expiresAt.toISOString()
        };

        await upsertKey(record);

        res.json({
            success: true,
            message: `បង្កើត Key (${validDays} ថ្ងៃ) និងរក្សាទុកក្នុង Database បានជោគជ័យ!`,
            data: record
        });
    } catch (err) {
        res.status(500).json({ success: false, message: `មិនអាចរក្សាទុក Key ក្នុង Database បានទេ: ${err.message}` });
    }
});

// ផ្ទៀងផ្ទាត់ Key ពី App (.exe / app.py) តាមរយៈ API
app.post('/api/verify-key', async (req, res) => {
    const secret = req.headers['x-api-secret'];
    if (secret && secret !== API_SECRET) {
        return res.status(403).json({ valid: false, message: 'Invalid API Secret' });
    }

    const { key } = req.body || {};
    if (!key) {
        return res.status(400).json({ valid: false, message: 'សូមបញ្ចូល Key ជាមុនសិន!' });
    }

    const keys = await readKeys();
    const found = keys.find(item => item.key === String(key).trim());
    if (!found) {
        return res.status(404).json({ valid: false, message: '❌ Key នេះមិនមានក្នុង Database របស់ Website ទេ!' });
    }

    const now = new Date();
    const exp = new Date(found.expires_at);
    if (now > exp) {
        return res.status(403).json({
            valid: false,
            expired: true,
            message: `⛔ Key រយៈពេល ${found.days} ថ្ងៃនេះបានអស់សុពលភាពហើយ!`
        });
    }

    const daysLeft = Math.max(1, Math.ceil((exp - now) / (1000 * 60 * 60 * 24)));
    res.json({
        valid: true,
        message: 'Key ត្រឹមត្រូវ!',
        details: { ...found, days_left: daysLeft }
    });
});

app.get('/api/keys', async (req, res) => {
    const list = await readKeys();
    res.json(list);
});

app.delete('/api/keys/:keyCode', async (req, res) => {
    try {
        await deleteKeyByCode(decodeURIComponent(req.params.keyCode));
        res.json({ success: true });
    } catch (err) {
        res.status(500).json({ success: false, message: err.message });
    }
});

const PORT = process.env.PORT || 5000;
app.listen(PORT, () => {
    console.log(`✅ Website Generate Key (ចិនរិទ្ធី) កំពុងដំណើរការនៅ http://localhost:${PORT}`);
    console.log(`🗄️ Database Mode: ${FIREBASE_DB_URL ? 'Firebase Realtime Database' : 'Local JSON fallback'}`);
});
