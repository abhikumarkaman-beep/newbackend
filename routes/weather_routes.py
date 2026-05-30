# KrishiConnect AI - Weather API Routes
from flask import Blueprint, jsonify, request
from services.weather_service import WeatherService
from database import get_db
import threading
import uuid
from datetime import datetime

weather_bp = Blueprint('weather', __name__)
weather_service = WeatherService()
_all_states_jobs = {}
_all_states_jobs_lock = threading.Lock()


def _now_iso():
    return datetime.utcnow().isoformat() + 'Z'


def _get_all_states_district_summary():
    """Return active district totals grouped by state for all-state weather jobs."""
    conn = get_db()
    try:
        rows = conn.execute("""
            SELECT state, COUNT(*) as district_count
            FROM districts
            WHERE is_active = 1
            GROUP BY state
            ORDER BY state
        """).fetchall()
        states = [dict(row) for row in rows]
        return {
            'states': states,
            'total_districts': sum(row['district_count'] for row in states),
        }
    finally:
        conn.close()


def _set_all_states_job(job_id, **updates):
    with _all_states_jobs_lock:
        job = _all_states_jobs.get(job_id)
        if not job:
            return
        job.update(updates)
        job['updated_at'] = _now_iso()


def _run_all_states_weather_job(job_id):
    try:
        results = weather_service.batch_fetch(season=None, max_workers=10)
        completed = results.get('success', 0) + results.get('cached', 0)
        failed = results.get('failed', 0)
        _set_all_states_job(
            job_id,
            status='done',
            completed=completed,
            failed=failed,
            fetched=results.get('success', 0),
            cached=results.get('cached', 0),
            total_districts=results.get('total', 0),
            details=results.get('details', []),
            error=None,
        )
    except Exception as e:
        _set_all_states_job(job_id, status='failed', error=str(e))


def _job_response(job):
    return {
        'job_id': job['job_id'],
        'total_districts': job['total_districts'],
        'completed': job['completed'],
        'failed': job['failed'],
        'status': job['status'],
        'fetched': job.get('fetched', 0),
        'cached': job.get('cached', 0),
        'states': job.get('states', []),
        'error': job.get('error'),
        'created_at': job.get('created_at'),
        'updated_at': job.get('updated_at'),
    }


@weather_bp.route('/api/weather/<int:district_id>', methods=['GET'])
def get_weather(district_id):
    """Get 7-day weather forecast for a district"""
    conn = get_db()
    district = conn.execute(
        "SELECT * FROM districts WHERE id = ?", (district_id,)
    ).fetchone()
    conn.close()
    
    if not district:
        return jsonify({'error': 'District not found'}), 404
    
    result = weather_service.fetch_and_cache(
        district['id'], district['latitude'], district['longitude']
    )
    
    # Check for weather alerts
    alerts = []
    if result.get('summary'):
        alerts = weather_service.should_send_weather_alert(result['summary'])
    
    return jsonify({
        'district': dict(district),
        'weather': result,
        'alerts': alerts
    })


@weather_bp.route('/api/weather/batch', methods=['POST'])
def batch_weather():
    """Fetch weather for all districts in a season"""
    data = request.json or {}
    season = data.get('season', 'Kharif')
    
    results = weather_service.batch_fetch(season=season, max_workers=10)
    
    return jsonify({
        'season': season,
        'total_districts': results['total'],
        'fetched': results['success'],
        'cached': results['cached'],
        'failed': results['failed'],
    })


@weather_bp.route('/api/weather/run-all-states', methods=['POST'])
def run_all_states_weather():
    """Start all-state weather fetching in the background."""
    summary = _get_all_states_district_summary()
    job_id = str(uuid.uuid4())[:12]
    now = _now_iso()
    job = {
        'job_id': job_id,
        'total_districts': summary['total_districts'],
        'completed': 0,
        'failed': 0,
        'fetched': 0,
        'cached': 0,
        'status': 'running',
        'states': summary['states'],
        'details': [],
        'error': None,
        'created_at': now,
        'updated_at': now,
    }

    with _all_states_jobs_lock:
        _all_states_jobs[job_id] = job

    worker = threading.Thread(
        target=_run_all_states_weather_job,
        args=(job_id,),
        daemon=True,
    )
    worker.start()

    return jsonify(_job_response(job)), 202


@weather_bp.route('/api/weather/run-all-states/status/<job_id>', methods=['GET'])
def all_states_weather_status(job_id):
    """Return progress for an all-state weather fetching job."""
    with _all_states_jobs_lock:
        job = _all_states_jobs.get(job_id)
        if not job:
            return jsonify({'error': 'Weather job not found'}), 404
        return jsonify(_job_response(job))


@weather_bp.route('/api/weather/test', methods=['GET'])
def test_weather():
    """Quick test - fetch weather for Delhi"""
    result = weather_service.fetch_forecast(28.6139, 77.2090)
    return jsonify({
        'location': 'New Delhi (test)',
        'result': result
    })
