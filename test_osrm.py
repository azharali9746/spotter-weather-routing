import json
import urllib.request
import urllib.error

# Coordinates (longitude, latitude)
# Chicago: 41.8781° N, 87.6298° W -> (-87.6298, 41.8781)
# Dallas: 32.7767° N, 96.7970° W -> (-96.7970, 32.7767)
chicago = (-87.6298, 41.8781)
dallas = (-96.7970, 32.7767)

url = (
    f"https://router.project-osrm.org/route/v1/driving/"
    f"{chicago[0]},{chicago[1]};{dallas[0]},{dallas[1]}"
    f"?alternatives=true&overview=false"
)

headers = {
    "User-Agent": "OSRM-Test-Script/1.0 (Python urllib)"
}

req = urllib.request.Request(url, headers=headers)

try:
    with urllib.request.urlopen(req, timeout=15) as response:
        data = json.loads(response.read().decode("utf-8"))

    code = data.get("code")
    if code != "Ok":
        print(f"OSRM returned status: {code}")
        print(data)
        exit(1)

    routes = data.get("routes", [])
    print(f"Total routes returned: {len(routes)}\n")

    METERS_TO_MILES = 0.000621371
    SECONDS_TO_HOURS = 1 / 3600.0

    for idx, route in enumerate(routes, start=1):
        distance_meters = route.get("distance", 0)
        duration_seconds = route.get("duration", 0)

        distance_miles = distance_meters * METERS_TO_MILES
        duration_hours = duration_seconds * SECONDS_TO_HOURS

        summary = route.get("legs", [{}])[0].get("summary", "N/A")

        print(f"Route {idx}:")
        print(f"  Summary / Via : {summary}")
        print(f"  Distance      : {distance_miles:.2f} miles")
        print(f"  Duration      : {duration_hours:.2f} hours")
        print()

except urllib.error.URLError as e:
    print(f"Request failed: {e}")
except Exception as e:
    print(f"An unexpected error occurred: {e}")
