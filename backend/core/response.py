def format_response(user_id: str, message: str, response: str):
    return {
        "user_id": user_id,
        "message": message,
        "response": response
    }