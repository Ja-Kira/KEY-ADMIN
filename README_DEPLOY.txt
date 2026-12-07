របៀប Deploy Website Generate Key & ភ្ជាប់ជាមួយ App (.exe)
============================================================
1. ដាក់ files ក្នុង folder ChinRithy_Key_Generator_Web ឡើង GitHub ហើយ Deploy លើ Render (Web Service, Build: npm install, Start: node server.js)។
2. កំណត់ Environment Variables លើ Render៖
   - FIREBASE_DB_URL = https://your-project-id-default-rtdb.firebaseio.com
   - KEY_API_SECRET = CHINRITHY_SECRET_2026
3. យក Link Website ដែល Deploy រួច បន្ថែម /api/verify-key ឧទាហរណ៍៖
   https://your-key-web.onrender.com/api/verify-key
4. ដាក់ Link នោះក្នុង KEY_VERIFY_API_URL (ឬវាយផ្ទាល់ក្នុងផ្ទាំងផ្ទៀងផ្ទាត់ Key ពេលបើក App .exe)។
