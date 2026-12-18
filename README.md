# Hotel Automation System

## Overview
A Python-based Hotel Automation System designed to simplify daily hotel operations through REST API integration.

## Features
- Room availability management
- Guest booking management
- Automatic room assignment
- Guest preference handling
- Room cleaning management
- Maintenance and repair tracking
- Guest message handling
- Room blocking and unblocking

## Technologies Used
- Python
- REST API
- Requests Library
- JSON
- Command Line Interface (CLI)

## API Configuration

The application connects to the hotel API:

`https://ai-interview.azzurrohotels.com/api/hotel/v1`

Set your API key using an environment variable.

**Windows CMD:**
```bat
set "HOTEL_KEY=YOUR_API_KEY"
```

Run the application:

```bat
py hotel.py
```

## Available Commands
- `rooms` – View room information
- `bookings` – View bookings
- `assign BOOKING ROOM` – Assign a room
- `clean ROOM` – Mark a room as cleaned
- `repair ROOM` – Handle maintenance
- `block ROOM` – Block a room
- `unblock ROOM` – Unblock a room

## Project Structure

```text
hotel-automation-system/
├── hotel.py
└── README.md
```

## Note
This project was developed as part of a hotel automation coding assessment. During final testing, an API authentication issue prevented successful server communication.

## Author
Dhruvi Jetani

GitHub: https://github.com/dhruvijetani217/projects