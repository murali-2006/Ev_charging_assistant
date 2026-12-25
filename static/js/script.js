/* Shared frontend helpers for Smart EV Charging Assistant */

window.EVApp = (function () {
    function getCsrfToken() {
        const meta = document.querySelector('meta[name="csrf-token"]');
        return meta ? meta.getAttribute('content') : '';
    }

    function escapeHTML(value) {
        return String(value ?? '').replace(/[&<>"']/g, function (ch) {
            const entities = {
                '&': '&amp;',
                '<': '&lt;',
                '>': '&gt;',
                '"': '&quot;',
                "'": '&#39;'
            };
            return entities[ch];
        });
    }

    const LOW_ACCURACY_THRESHOLD_METERS = 1000;

    function detectLocation(options) {
        return new Promise(function (resolve, reject) {
            if (!navigator.geolocation) {
                reject(new Error('Geolocation is not supported by your browser.'));
                return;
            }
            navigator.geolocation.getCurrentPosition(
                function (position) {
                    const lat = position && position.coords ? position.coords.latitude : NaN;
                    const lon = position && position.coords ? position.coords.longitude : NaN;
                    const accuracy = position && position.coords ? position.coords.accuracy : NaN;

                    if (
                        !Number.isFinite(lat) || !Number.isFinite(lon) ||
                        lat < -90 || lat > 90 || lon < -180 || lon > 180
                    ) {
                        reject(new Error('Your browser returned invalid coordinates. Please check your device location settings and try again.'));
                        return;
                    }

                    const safeAccuracy = Number.isFinite(accuracy) && accuracy >= 0 ? accuracy : null;
                    resolve({
                        lat: lat,
                        lon: lon,
                        accuracy: safeAccuracy,
                        timestamp: position.timestamp || Date.now(),
                        isLowAccuracy: safeAccuracy !== null && safeAccuracy > LOW_ACCURACY_THRESHOLD_METERS
                    });
                },
                function (error) {
                    if (error.code === error.PERMISSION_DENIED) {
                        reject(new Error('Location permission denied. Please allow location access in your browser settings and reload the page.'));
                    } else if (error.code === error.POSITION_UNAVAILABLE) {
                        reject(new Error('Location information is currently unavailable from your device or network. Check Windows Location Services / Wi-Fi and try again.'));
                    } else if (error.code === error.TIMEOUT) {
                        reject(new Error('Location request timed out while waiting for a fresh fix. Please ensure location services are enabled and try again.'));
                    } else {
                        reject(new Error('Unable to detect your current location. Please try again.'));
                    }
                },
                Object.assign({
                    enableHighAccuracy: true,
                    timeout: 20000,
                    maximumAge: 0
                }, options || {})
            );
        });
    }

    function formatAccuracyWarning(pos) {
        if (!pos) return '';
        const accText = pos.accuracy !== null ? `±${Math.round(pos.accuracy)} m` : 'unknown accuracy';
        if (pos.isLowAccuracy) {
            return (
                `Low location accuracy reported (${accText}). ` +
                'On laptops/desktops without GPS, Chrome estimates location from Wi-Fi or ISP network data, ' +
                'which can place you in a different city (such as an ISP hub). ' +
                'Try testing on a phone with GPS or turning off any VPN.'
            );
        }
        return '';
    }

    function compatibilityBadgeClass(code) {
        if (code === 'compatible') return 'badge badge-success';
        if (code === 'incompatible') return 'badge badge-danger';
        return 'badge badge-warning';
    }

    function reachabilityBadgeClass(code) {
        if (code === 'safe') return 'badge badge-success';
        if (code === 'borderline') return 'badge badge-warning';
        return 'badge badge-danger';
    }

    function directionsUrl(userLat, userLon, destLat, destLon) {
        return (
            'https://www.openstreetmap.org/directions?engine=fossgis_osrm_car&route=' +
            encodeURIComponent(userLat + ',' + userLon + ';' + destLat + ',' + destLon)
        );
    }

    function reportUrl(station) {
        const params = new URLSearchParams();
        if (station.db_id) {
            params.set('station_id', station.db_id);
        }
        if (station.osm_id) {
            params.set('osm_id', station.osm_id);
        }
        if (station.name) {
            params.set('station_name', station.name);
        }
        return '/reports?' + params.toString();
    }

    return {
        getCsrfToken,
        escapeHTML,
        detectLocation,
        formatAccuracyWarning,
        compatibilityBadgeClass,
        reachabilityBadgeClass,
        directionsUrl,
        reportUrl
    };
})();

// Dashboard quick location check button (safe guard when element absent)
document.addEventListener('DOMContentLoaded', function () {
    const locationButton = document.getElementById('location-btn');
    const locationResult = document.getElementById('location-result');
    if (locationButton && locationResult) {
        locationButton.addEventListener('click', async function () {
            locationButton.disabled = true;
            locationResult.className = 'alert alert-info';
            locationResult.textContent = 'Detecting your current location...';
            try {
                const pos = await window.EVApp.detectLocation();
                const accText = pos.accuracy !== null ? '±' + Math.round(pos.accuracy) + ' m' : 'unknown';
                const warning = window.EVApp.formatAccuracyWarning(pos);
                locationResult.className = warning ? 'alert alert-warning' : 'alert alert-success';
                locationResult.textContent =
                    'Detected: ' + pos.lat.toFixed(6) + ', ' + pos.lon.toFixed(6) +
                    ' (accuracy: ' + accText + '). ' +
                    (warning || 'Open Find Nearby Stations to search around you.');
            } catch (err) {
                locationResult.className = 'alert alert-danger';
                locationResult.textContent = err.message;
            } finally {
                locationButton.disabled = false;
            }
        });
    }
});
