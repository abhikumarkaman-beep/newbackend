# KrishiConnect AI - Weather Service (Open-Meteo, FREE, NO API KEY)
import requests
import sqlite3
import json
import time
import concurrent.futures
from datetime import datetime
from config import Config
from database import get_db


class WeatherService:
    """Fetch 7-day weather forecast using Open-Meteo (free, unlimited)"""
    
    def __init__(self):
        self.base_url = Config.OPENMETEO_BASE_URL
    
    def fetch_forecast(self, lat, lon):
        """Fetch 7-day forecast for a single location"""
        params = {
            "latitude": lat,
            "longitude": lon,
            "daily": [
                "temperature_2m_max",
                "temperature_2m_min", 
                "precipitation_sum",
                "rain_sum",
                "relative_humidity_2m_mean",
                "wind_speed_10m_max"
            ],
            "timezone": "Asia/Kolkata",
            "forecast_days": 7
        }
        
        try:
            resp = requests.get(self.base_url, params=params, timeout=15)
            resp.raise_for_status()
            data = resp.json()
            
            daily = data.get('daily', {})
            dates = daily.get('time', [])
            
            forecast = []
            for i in range(len(dates)):
                forecast.append({
                    'date': dates[i],
                    'temp_max': daily['temperature_2m_max'][i],
                    'temp_min': daily['temperature_2m_min'][i],
                    'rainfall': daily['precipitation_sum'][i] or 0,
                    'rain': daily['rain_sum'][i] or 0,
                    'humidity': daily['relative_humidity_2m_mean'][i] or 0,
                    'wind_speed': daily['wind_speed_10m_max'][i] or 0,
                })
            
            # Calculate summary stats
            summary = self._calculate_summary(forecast)
            
            return {
                'forecast': forecast,
                'summary': summary,
                'location': {'lat': lat, 'lon': lon},
                'fetched_at': datetime.now().isoformat()
            }
        
        except requests.RequestException as e:
            return {'error': str(e), 'forecast': [], 'summary': {}}
    
    def _calculate_summary(self, forecast):
        """Calculate weekly weather summary for disease matching"""
        if not forecast:
            return {}
        
        temps = [(d['temp_max'] + d['temp_min']) / 2 for d in forecast]
        
        return {
            'avg_temp': round(sum(temps) / len(temps), 1),
            'max_temp': max(d['temp_max'] for d in forecast),
            'min_temp': min(d['temp_min'] for d in forecast),
            'avg_humidity': round(sum(d['humidity'] for d in forecast) / len(forecast), 1),
            'total_rainfall': round(sum(d['rainfall'] for d in forecast), 1),
            'rainy_days': sum(1 for d in forecast if d['rainfall'] > 5),
            'avg_wind_speed': round(sum(d['wind_speed'] for d in forecast) / len(forecast), 1),
            'consecutive_wet_days': self._count_consecutive_wet(forecast),
        }
    
    def _count_consecutive_wet(self, forecast):
        """Count max consecutive days with rainfall > 2mm"""
        max_wet = 0
        current = 0
        for d in forecast:
            if d['rainfall'] > 2:
                current += 1
                max_wet = max(max_wet, current)
            else:
                current = 0
        return max_wet
    
    def fetch_and_cache(self, district_id, lat, lon):
        """Fetch weather and store in database cache"""
        cached_result = self.get_cached_forecast(district_id)
        if cached_result:
            return cached_result
        
        # Fetch fresh data
        result = self.fetch_forecast(lat, lon)
        
        if 'error' not in result and result['summary']:
            self.save_forecast_cache(district_id, result)
        
        result['cached'] = False
        return result
    
    def get_cached_forecast(self, district_id):
        """Return recent cached weather if it exists."""
        conn = get_db()
        try:
            cached = conn.execute("""
                SELECT * FROM weather_cache 
                WHERE district_id = ? 
                AND fetched_at > datetime('now', '-6 hours')
                ORDER BY fetched_at DESC LIMIT 1
            """, (district_id,)).fetchone()
            
            if cached:
                return {
                    'forecast': json.loads(cached['forecast_json']),
                    'summary': {
                        'avg_temp': cached['avg_temp'],
                        'avg_humidity': cached['avg_humidity'],
                        'total_rainfall': cached['total_rainfall'],
                        'max_temp': cached['max_temp'],
                        'min_temp': cached['min_temp'],
                        'rainy_days': cached['rainy_days'],
                    },
                    'cached': True
                }
            
            return None
        finally:
            conn.close()
    
    def save_forecast_cache(self, district_id, result):
        """Store a freshly fetched forecast in the weather cache."""
        s = result['summary']
        conn = get_db()
        try:
            conn.execute("""
                INSERT INTO weather_cache 
                (district_id, forecast_json, avg_temp, avg_humidity, 
                 total_rainfall, max_temp, min_temp, rainy_days)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                district_id, json.dumps(result['forecast']),
                s['avg_temp'], s['avg_humidity'], s['total_rainfall'],
                s['max_temp'], s['min_temp'], s['rainy_days']
            ))
            conn.commit()
        finally:
            conn.close()
    
    def batch_fetch(self, season=None, max_workers=10):
        """Fetch weather for all active districts using Open-Meteo multi-location API."""
        conn = get_db()
        
        query = """
            SELECT DISTINCT d.id, d.state, d.district, d.latitude, d.longitude
            FROM districts d
            JOIN district_crops dc ON d.id = dc.district_id
            WHERE d.is_active = 1
        """
        params = []
        if season:
            query += " AND dc.season = ?"
            params.append(season)
        
        districts = conn.execute(query, params).fetchall()
        conn.close()
        
        total = len(districts)
        results = {'success': 0, 'failed': 0, 'cached': 0, 'details': []}

        uncached = []
        for district_row in districts:
            district = dict(district_row)
            try:
                cached = self.get_cached_forecast(district['id'])
                if cached:
                    results['cached'] += 1
                    results['details'].append({
                        'district_id': district['id'],
                        'district': district['district'],
                        'state': district['state'],
                        'status': 'cached',
                        'summary': cached.get('summary', {}),
                    })
                else:
                    uncached.append(district)
            except Exception as e:
                results['failed'] += 1
                results['details'].append({
                    'district_id': district['id'],
                    'district': district['district'],
                    'state': district['state'],
                    'status': 'error',
                    'error': str(e)
                })

        if not uncached:
            results['total'] = total
            return results

        try:
            import openmeteo_requests
        except ImportError as e:
            message = "openmeteo-requests is not installed. Run: pip install openmeteo-requests"
            for district in uncached:
                results['failed'] += 1
                results['details'].append({
                    'district_id': district['id'],
                    'district': district['district'],
                    'state': district['state'],
                    'status': 'error',
                    'error': message,
                })
            results['total'] = total
            return results

        daily_variables = [
            "temperature_2m_max",
            "temperature_2m_min",
            "precipitation_sum",
            "rain_sum",
            "relative_humidity_2m_mean",
            "wind_speed_10m_max",
        ]
        
        try:
            client = openmeteo_requests.Client()
            responses = client.weather_api(self.base_url, params={
                "latitude": [d['latitude'] for d in uncached],
                "longitude": [d['longitude'] for d in uncached],
                "daily": daily_variables,
                "timezone": "Asia/Kolkata",
                "forecast_days": 7,
            })
        except Exception as e:
            for district in uncached:
                results['failed'] += 1
                results['details'].append({
                    'district_id': district['id'],
                    'district': district['district'],
                    'state': district['state'],
                    'status': 'error',
                    'error': str(e),
                })
            results['total'] = total
            return results

        def value_or_zero(values, index):
            try:
                value = values[index]
                if value is None or value != value:
                    return 0
                return float(value)
            except Exception:
                return 0

        for district, response in zip(uncached, responses):
            try:
                daily = response.Daily()
                if daily is None:
                    raise ValueError("Daily weather data missing")

                variable_values = [
                    daily.Variables(i).ValuesAsNumpy()
                    for i in range(len(daily_variables))
                ]
                dates = [
                    datetime.fromtimestamp(daily.Time() + i * daily.Interval()).date().isoformat()
                    for i in range(len(variable_values[0]))
                ]

                forecast = []
                for i, date in enumerate(dates):
                    forecast.append({
                        'date': date,
                        'temp_max': value_or_zero(variable_values[0], i),
                        'temp_min': value_or_zero(variable_values[1], i),
                        'rainfall': value_or_zero(variable_values[2], i),
                        'rain': value_or_zero(variable_values[3], i),
                        'humidity': value_or_zero(variable_values[4], i),
                        'wind_speed': value_or_zero(variable_values[5], i),
                    })

                summary = self._calculate_summary(forecast)
                if not summary:
                    raise ValueError("Weather summary could not be calculated")

                result = {
                    'forecast': forecast,
                    'summary': summary,
                    'location': {'lat': district['latitude'], 'lon': district['longitude']},
                    'fetched_at': datetime.now().isoformat(),
                    'cached': False,
                }
                self.save_forecast_cache(district['id'], result)

                results['success'] += 1
                results['details'].append({
                    'district_id': district['id'],
                    'district': district['district'],
                    'state': district['state'],
                    'status': 'fetched',
                    'summary': summary,
                })
            except Exception as e:
                results['failed'] += 1
                results['details'].append({
                    'district_id': district['id'],
                    'district': district['district'],
                    'state': district['state'],
                    'status': 'error',
                    'error': str(e),
                })

        if len(responses) < len(uncached):
            for district in uncached[len(responses):]:
                results['failed'] += 1
                results['details'].append({
                    'district_id': district['id'],
                    'district': district['district'],
                    'state': district['state'],
                    'status': 'error',
                    'error': 'Open-Meteo response missing for this district',
                })
        
        results['total'] = total
        return results
    
    def should_send_weather_alert(self, summary):
        """Check if weather is extreme enough for an alert"""
        alerts = []
        
        if summary.get('total_rainfall', 0) > 100:
            alerts.append({
                'type': 'heavy_rain',
                'message': f"Heavy rainfall expected: {summary['total_rainfall']}mm in 7 days",
                'severity': 'high'
            })
        
        if summary.get('max_temp', 0) > 42:
            alerts.append({
                'type': 'heat_wave',
                'message': f"Extreme heat: {summary['max_temp']}C expected",
                'severity': 'high'
            })
        
        if summary.get('avg_humidity', 0) > 90:
            alerts.append({
                'type': 'high_humidity',
                'message': f"Very high humidity: {summary['avg_humidity']}% - fungal risk",
                'severity': 'medium'
            })
        
        if summary.get('consecutive_wet_days', 0) >= 4:
            alerts.append({
                'type': 'prolonged_rain',
                'message': f"{summary['consecutive_wet_days']} consecutive wet days - disease risk high",
                'severity': 'high'
            })
        
        return alerts
