# LeadForge AI — MVP Starter

## Start locally (Windows)
1. Install Python 3.10+ and Node.js 18+.
2. Backend terminal:
   ```powershell
   cd backend
   py -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   uvicorn app.main:app --reload
   ```
3. Frontend terminal:
   ```powershell
   cd frontend
   npm install
   npm run dev
   ```
4. Open the local Vite URL (usually http://localhost:5173). API docs: http://127.0.0.1:8000/docs.

The current provider is deliberately a **demo fixture**, not live internet discovery. It creates clearly labelled demo records so you can test the workflow. Real discovery requires configuring a permitted search API and implementing its adapter. Never treat demo data as real leads.
