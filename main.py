"""
GetYourGuide Supplier API Implementation
Implements the mandatory GYG supplier-side endpoints for integration testing.
"""

import os
import uuid
import secrets
from datetime import datetime, timedelta
from typing import Optional

from dotenv import load_dotenv
from fastapi import FastAPI, Request, Depends, Query
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.responses import JSONResponse

load_dotenv()

app = FastAPI(title="Routiq GYG Supplier API", version="1.0.0")
security = HTTPBasic()

# --- Config ---
GYG_WEBHOOK_USERNAME = os.getenv("GYG_WEBHOOK_USERNAME", os.getenv("WEBHOOK_USERNAME", "daniel.welsh@routiq.ai"))
GYG_WEBHOOK_PASSWORD = os.getenv("GYG_WEBHOOK_PASSWORD", os.getenv("WEBHOOK_PASSWORD", ""))
TIMEZONE_OFFSET = "+08:00"  # Bali / Singapore (WITA)

# --- In-memory stores ---
reservations = {}  # reservationReference -> {data}
bookings = {}      # bookingReference -> {data}
# Track GYG booking references to support idempotent booking retries
gyg_booking_to_booking_ref = {}  # gygBookingReference -> bookingReference


# --- Auth ---
def verify_auth(credentials: HTTPBasicCredentials = Depends(security)):
    if not secrets.compare_digest(credentials.username, GYG_WEBHOOK_USERNAME):
        return None
    if not secrets.compare_digest(credentials.password, GYG_WEBHOOK_PASSWORD):
        return None
    return credentials


def auth_required(credentials: HTTPBasicCredentials = Depends(security)):
    result = verify_auth(credentials)
    if result is None:
        return JSONResponse(
            status_code=200,
            content={"errorCode": "AUTHORIZATION_FAILURE",
                     "errorMessage": "The provided authentication credentials are not valid."}
        )
    return result


# Dependency that checks auth and returns error response or None
async def check_auth(request: Request):
    from fastapi.security.utils import get_authorization_scheme_param
    import base64
    authorization = request.headers.get("Authorization")
    if not authorization:
        return {"errorCode": "AUTHORIZATION_FAILURE",
                "errorMessage": "The provided authentication credentials are not valid."}
    scheme, param = get_authorization_scheme_param(authorization)
    if scheme.lower() != "basic":
        return {"errorCode": "AUTHORIZATION_FAILURE",
                "errorMessage": "The provided authentication credentials are not valid."}
    try:
        data = base64.b64decode(param).decode("utf-8")
        username, _, password = data.partition(":")
    except Exception:
        return {"errorCode": "AUTHORIZATION_FAILURE",
                "errorMessage": "The provided authentication credentials are not valid."}
    if not secrets.compare_digest(username, GYG_WEBHOOK_USERNAME):
        return {"errorCode": "AUTHORIZATION_FAILURE",
                "errorMessage": "The provided authentication credentials are not valid."}
    if not secrets.compare_digest(password, GYG_WEBHOOK_PASSWORD):
        return {"errorCode": "AUTHORIZATION_FAILURE",
                "errorMessage": "The provided authentication credentials are not valid."}
    return None  # Auth OK


# --- Product Catalog ---
# Puppy Yoga sessions - configurable per product ID
PRODUCTS = {
    # Time point for Individuals
    "PUPPY-YOGA-001": {
        "type": "time_point",
        "pricing": "individual",
        "title": "Puppy Yoga Bali",
        "description": "A fun puppy yoga session in Bali",
        "timezone": TIMEZONE_OFFSET,
        "sessions": ["10:00:00", "14:30:00"],  # Daily session times
        "vacancies_per_session": 15,
        "currency": "IDR",
        "prices": [
            {"category": "ADULT", "price": 600000},
            {"category": "CHILD", "price": 400000},
        ],
        "min_participants": 1,
        "max_participants": 15,
        "destination": {"city": "Bali", "country": "IDN"},
    },
    # Time point for Groups
    "PUPPY-YOGA-GRP": {
        "type": "time_point",
        "pricing": "group",
        "title": "Puppy Yoga Bali - Group",
        "description": "A fun puppy yoga group session in Bali",
        "timezone": TIMEZONE_OFFSET,
        "sessions": ["10:00:00", "14:30:00"],
        "vacancies_per_session": 5,  # 5 groups max
        "currency": "IDR",
        "prices": [
            {"category": "GROUP", "price": 3000000},
        ],
        "min_participants": 1,
        "max_participants": 5,
        "destination": {"city": "Bali", "country": "IDN"},
    },
    # Time period for Individuals
    "PUPPY-YOGA-TP": {
        "type": "time_period",
        "pricing": "individual",
        "title": "Puppy Yoga Bali - Open Session",
        "description": "Drop-in puppy yoga during opening hours",
        "timezone": TIMEZONE_OFFSET,
        "opening_times": [{"fromTime": "09:00", "toTime": "17:00"}],
        "vacancies_per_session": 20,
        "currency": "IDR",
        "prices": [
            {"category": "ADULT", "price": 500000},
            {"category": "CHILD", "price": 300000},
        ],
        "min_participants": 1,
        "max_participants": 20,
        "destination": {"city": "Bali", "country": "IDN"},
    },
    # Time period for Groups
    "PUPPY-YOGA-TPG": {
        "type": "time_period",
        "pricing": "group",
        "title": "Puppy Yoga Bali - Group Open Session",
        "description": "Drop-in group puppy yoga during opening hours",
        "timezone": TIMEZONE_OFFSET,
        "opening_times": [{"fromTime": "09:00", "toTime": "17:00"}],
        "vacancies_per_session": 5,
        "currency": "IDR",
        "prices": [
            {"category": "GROUP", "price": 2500000},
        ],
        "min_participants": 1,
        "max_participants": 5,
        "destination": {"city": "Bali", "country": "IDN"},
    },
}

# Track booked/reserved vacancies: key = (productId, dateTime) -> count reserved
reserved_vacancies = {}  # (productId, dateTime_str) -> int


def get_available_vacancies(product_id: str, datetime_str: str) -> int:
    product = PRODUCTS.get(product_id)
    if not product:
        return 0
    base = product["vacancies_per_session"]
    reserved = reserved_vacancies.get((product_id, datetime_str), 0)
    return max(0, base - reserved)


def generate_availabilities(product_id: str, from_dt: str, to_dt: str) -> list:
    product = PRODUCTS.get(product_id)
    if not product:
        return []

    # Parse date range
    try:
        from_date = datetime.fromisoformat(from_dt).date()
        to_date = datetime.fromisoformat(to_dt).date()
    except ValueError:
        return []

    availabilities = []
    current = from_date
    tz = product["timezone"]

    while current <= to_date:
        if product["type"] == "time_point":
            for session_time in product["sessions"]:
                dt_str = f"{current.isoformat()}T{session_time}{tz}"
                vacancy = get_available_vacancies(product_id, dt_str)

                entry = {
                    "dateTime": dt_str,
                    "productId": product_id,
                    "vacancies": vacancy,
                    "currency": product["currency"],
                    "pricesByCategory": {
                        "retailPrices": [
                            {"category": p["category"], "price": p["price"]}
                            for p in product["prices"]
                        ]
                    },
                }
                availabilities.append(entry)

        elif product["type"] == "time_period":
            dt_str = f"{current.isoformat()}T00:00:00{tz}"
            vacancy = get_available_vacancies(product_id, dt_str)

            entry = {
                "dateTime": dt_str,
                "productId": product_id,
                "vacancies": vacancy,
                "currency": product["currency"],
                "openingTimes": product["opening_times"],
                "pricesByCategory": {
                    "retailPrices": [
                        {"category": p["category"], "price": p["price"]}
                        for p in product["prices"]
                    ]
                },
            }
            availabilities.append(entry)

        current += timedelta(days=1)

    return availabilities


# --- Health / Root ---
@app.get("/")
async def root():
    return {
        "message": "Routiq GYG Supplier API",
        "version": "1.0.0",
        "status": "running",
        "endpoints": {
            "availability": "GET /1/get-availabilities/",
            "reserve": "POST /1/reserve/",
            "cancel_reservation": "POST /1/cancel-reservation/",
            "book": "POST /1/book/",
            "cancel_booking": "POST /1/cancel-booking/",
        },
    }


@app.get("/health")
async def health():
    return {
        "status": "healthy",
        "timestamp": datetime.utcnow().isoformat(),
        "auth_configured": bool(GYG_WEBHOOK_PASSWORD),
        "products_loaded": len(PRODUCTS),
    }


# --- 1. GET /1/get-availabilities/ ---
@app.get("/1/get-availabilities/")
@app.get("/1/get-availabilities")
async def get_availabilities(
    request: Request,
    productId: str = Query(...),
    fromDateTime: str = Query(...),
    toDateTime: str = Query(...),
):
    auth_error = await check_auth(request)
    if auth_error:
        return JSONResponse(status_code=200, content=auth_error)

    if productId not in PRODUCTS:
        return {"errorCode": "INVALID_PRODUCT",
                "errorMessage": f"Product {productId} does not exist."}

    availabilities = generate_availabilities(productId, fromDateTime, toDateTime)
    return {"data": {"availabilities": availabilities}}


# --- 2. POST /1/reserve/ ---
@app.post("/1/reserve/")
@app.post("/1/reserve")
async def reserve(request: Request):
    auth_error = await check_auth(request)
    if auth_error:
        return JSONResponse(status_code=200, content=auth_error)

    body = await request.json()
    data = body.get("data", {})

    product_id = data.get("productId")
    date_time = data.get("dateTime")
    booking_items = data.get("bookingItems", [])
    gyg_ref = data.get("gygBookingReference", "")

    # Validate product
    if product_id not in PRODUCTS:
        return {"errorCode": "INVALID_PRODUCT",
                "errorMessage": f"Product {product_id} does not exist."}

    product = PRODUCTS[product_id]

    # Validate ticket categories
    valid_categories = {p["category"] for p in product["prices"]}
    for item in booking_items:
        if item["category"] not in valid_categories:
            return {
                "errorCode": "INVALID_TICKET_CATEGORY",
                "errorMessage": f"The ticket category {item['category']} is not configured.",
                "ticketCategory": item["category"],
            }

    # Calculate total participants
    total_count = sum(item.get("count", 0) for item in booking_items)

    # Validate participant count
    if total_count < product["min_participants"] or total_count > product["max_participants"]:
        error = {
            "errorCode": "INVALID_PARTICIPANTS_CONFIGURATION",
            "errorMessage": f"Requires {product['min_participants']}-{product['max_participants']} participants.",
            "participantsConfiguration": {
                "min": product["min_participants"],
                "max": product["max_participants"],
            },
        }
        if product["pricing"] == "group":
            error["groupConfiguration"] = {"max": product["max_participants"]}
        return error

    # Check availability
    # For time_period products, normalize to midnight
    dt_key = date_time
    if product["type"] == "time_period":
        try:
            parsed = datetime.fromisoformat(date_time)
            dt_key = f"{parsed.date().isoformat()}T00:00:00{product['timezone']}"
        except ValueError:
            pass

    available = get_available_vacancies(product_id, dt_key)
    if available < total_count:
        return {
            "errorCode": "NO_AVAILABILITY",
            "errorMessage": f"Insufficient availability; requested {total_count}; available {available}.",
        }

    # Create reservation
    res_ref = f"RES-{uuid.uuid4().hex[:8].upper()}"
    expiration = datetime.utcnow() + timedelta(hours=1)

    reservations[res_ref] = {
        "reservationReference": res_ref,
        "productId": product_id,
        "dateTime": dt_key,
        "bookingItems": booking_items,
        "gygBookingReference": gyg_ref,
        "totalCount": total_count,
        "createdAt": datetime.utcnow().isoformat(),
        "expiration": expiration.isoformat() + "+00:00",
        "status": "active",
    }

    # Reserve the vacancies
    reserved_vacancies[(product_id, dt_key)] = reserved_vacancies.get((product_id, dt_key), 0) + total_count

    return {
        "data": {
            "reservationReference": res_ref,
            "reservationExpiration": expiration.isoformat() + "+00:00",
        }
    }


# --- 3. POST /1/cancel-reservation/ ---
@app.post("/1/cancel-reservation/")
@app.post("/1/cancel-reservation")
async def cancel_reservation(request: Request):
    auth_error = await check_auth(request)
    if auth_error:
        return JSONResponse(status_code=200, content=auth_error)

    body = await request.json()
    data = body.get("data", {})
    res_ref = data.get("reservationReference", "")

    if res_ref not in reservations:
        return {
            "errorCode": "INTERNAL_SYSTEM_FAILURE",
            "errorMessage": f"Reservation {res_ref} not found.",
        }

    reservation = reservations[res_ref]
    if reservation["status"] == "cancelled":
        return {"data": {}}  # Already cancelled, idempotent

    # Release vacancies
    key = (reservation["productId"], reservation["dateTime"])
    reserved_vacancies[key] = max(0, reserved_vacancies.get(key, 0) - reservation["totalCount"])

    reservation["status"] = "cancelled"
    return {"data": {}}


# --- 4. POST /1/book/ ---
@app.post("/1/book/")
@app.post("/1/book")
async def book(request: Request):
    auth_error = await check_auth(request)
    if auth_error:
        return JSONResponse(status_code=200, content=auth_error)

    body = await request.json()
    data = body.get("data", {})

    product_id = data.get("productId")
    res_ref = data.get("reservationReference", "")
    gyg_ref = data.get("gygBookingReference", "")
    booking_items = data.get("bookingItems", [])
    date_time = data.get("dateTime", "")
    travelers = data.get("travelers", [])

    # Idempotent: if this GYG reference was already booked, return the existing booking
    if gyg_ref in gyg_booking_to_booking_ref:
        existing_ref = gyg_booking_to_booking_ref[gyg_ref]
        if existing_ref in bookings:
            existing = bookings[existing_ref]
            # Check if this is a booking change (different dateTime or items)
            if existing.get("dateTime") != date_time or existing.get("bookingItems") != booking_items:
                # Booking change flow: create new booking
                pass
            else:
                # Same booking, return existing (idempotent retry)
                return {
                    "data": {
                        "bookingReference": existing_ref,
                        "tickets": existing["tickets"],
                    }
                }

    # Validate product
    if product_id not in PRODUCTS:
        return {"errorCode": "INVALID_PRODUCT",
                "errorMessage": f"Product {product_id} does not exist."}

    product = PRODUCTS[product_id]

    # Validate reservation exists (if provided)
    if res_ref and res_ref in reservations:
        reservation = reservations[res_ref]
        if reservation["status"] == "cancelled":
            return {
                "errorCode": "INVALID_RESERVATION",
                "errorMessage": "Reservation has been cancelled.",
            }
        if reservation["status"] == "booked":
            # Already booked from this reservation - check idempotent
            pass
        reservation["status"] = "booked"
    elif res_ref and res_ref not in reservations:
        # GYG may retry with a new reservation - try to reserve on-the-fly
        total_count = sum(item.get("count", 0) for item in booking_items)
        dt_key = date_time
        if product["type"] == "time_period":
            try:
                parsed = datetime.fromisoformat(date_time)
                dt_key = f"{parsed.date().isoformat()}T00:00:00{product['timezone']}"
            except ValueError:
                pass
        available = get_available_vacancies(product_id, dt_key)
        if available < total_count:
            return {
                "errorCode": "NO_AVAILABILITY",
                "errorMessage": f"Insufficient availability; requested {total_count}; available {available}.",
            }
        reserved_vacancies[(product_id, dt_key)] = reserved_vacancies.get((product_id, dt_key), 0) + total_count

    # Generate tickets
    tickets = []
    for item in booking_items:
        for _ in range(item.get("count", 1)):
            ticket_code = f"PY-{uuid.uuid4().hex[:10].upper()}"
            tickets.append({
                "category": item["category"],
                "ticketCode": ticket_code,
                "ticketCodeType": "QR_CODE",
            })

    # Create booking
    booking_ref = f"BK-{uuid.uuid4().hex[:8].upper()}"
    bookings[booking_ref] = {
        "bookingReference": booking_ref,
        "productId": product_id,
        "dateTime": date_time,
        "bookingItems": booking_items,
        "gygBookingReference": gyg_ref,
        "reservationReference": res_ref,
        "travelers": travelers,
        "tickets": tickets,
        "status": "confirmed",
        "createdAt": datetime.utcnow().isoformat(),
    }

    gyg_booking_to_booking_ref[gyg_ref] = booking_ref

    return {
        "data": {
            "bookingReference": booking_ref,
            "tickets": tickets,
        }
    }


# --- 5. POST /1/cancel-booking/ ---
@app.post("/1/cancel-booking/")
@app.post("/1/cancel-booking")
async def cancel_booking(request: Request):
    auth_error = await check_auth(request)
    if auth_error:
        return JSONResponse(status_code=200, content=auth_error)

    body = await request.json()
    data = body.get("data", {})
    booking_ref = data.get("bookingReference", "")
    product_id = data.get("productId", "")

    if booking_ref not in bookings:
        return {
            "errorCode": "INVALID_BOOKING",
            "errorMessage": f"Booking {booking_ref} not found.",
        }

    booking = bookings[booking_ref]
    if booking["status"] == "cancelled":
        return {"data": {}}  # Already cancelled, idempotent

    # Release vacancies
    product = PRODUCTS.get(booking["productId"])
    if product:
        dt_key = booking["dateTime"]
        if product["type"] == "time_period":
            try:
                parsed = datetime.fromisoformat(dt_key)
                dt_key = f"{parsed.date().isoformat()}T00:00:00{product['timezone']}"
            except ValueError:
                pass
        total = sum(item.get("count", 0) for item in booking.get("bookingItems", []))
        key = (booking["productId"], dt_key)
        reserved_vacancies[key] = max(0, reserved_vacancies.get(key, 0) - total)

    booking["status"] = "cancelled"
    return {"data": {}}


# --- Optional: Product Details ---
@app.get("/1/products/{productId}")
async def product_details(productId: str, request: Request):
    auth_error = await check_auth(request)
    if auth_error:
        return JSONResponse(status_code=200, content=auth_error)

    if productId not in PRODUCTS:
        return {"errorCode": "INVALID_PRODUCT",
                "errorMessage": f"Product {productId} does not exist."}

    product = PRODUCTS[productId]
    return {
        "data": {
            "supplierId": "routiq-puppy-yoga",
            "productTitle": product["title"],
            "productDescription": product["description"],
            "destinationLocation": product["destination"],
            "configuration": {
                "participantsConfiguration": {
                    "min": product["min_participants"],
                    "max": product["max_participants"],
                }
            },
        }
    }


# --- Optional: Pricing Categories ---
@app.get("/1/products/{productId}/pricing-categories/")
@app.get("/1/products/{productId}/pricing-categories")
async def pricing_categories(productId: str, request: Request):
    auth_error = await check_auth(request)
    if auth_error:
        return JSONResponse(status_code=200, content=auth_error)

    if productId not in PRODUCTS:
        return {"errorCode": "INVALID_PRODUCT",
                "errorMessage": f"Product {productId} does not exist."}

    product = PRODUCTS[productId]
    categories = []
    for p in product["prices"]:
        cat = {
            "category": p["category"],
            "minTicketAmount": 1,
            "maxTicketAmount": product["max_participants"],
            "price": [{"priceType": "RETAIL_PRICE", "price": p["price"], "currency": product["currency"]}],
        }
        if p["category"] == "GROUP":
            cat["groupSizeMin"] = 1
            cat["groupSizeMax"] = 15
        else:
            cat["ageFrom"] = 3 if p["category"] == "CHILD" else 18
            cat["ageTo"] = 17 if p["category"] == "CHILD" else 99
        categories.append(cat)

    return {"data": {"pricingCategories": categories}}


# --- Optional: Notification webhook ---
@app.post("/1/notify/")
@app.post("/1/notify")
async def notify(request: Request):
    auth_error = await check_auth(request)
    if auth_error:
        return JSONResponse(status_code=200, content=auth_error)

    body = await request.json()
    # Log and acknowledge
    print(f"GYG Notification received: {body}")
    return {"data": {}}


# --- Run ---
if __name__ == "__main__":
    import uvicorn
    port = int(os.getenv("PORT", 8080))
    uvicorn.run(app, host="0.0.0.0", port=port)
