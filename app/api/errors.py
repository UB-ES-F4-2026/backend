"""Respostes d'error comunes a totes les rutes."""
from fastapi import Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


def validation_error_response(_request: Request, error: RequestValidationError) -> JSONResponse:
    """El 422 de FastAPI, però sense `input`, el valor rebut.

    Pot ser una contrasenya, o Unicode invàlid (`\\ud800`) que no es pot codificar
    a la resposta i la convertiria en un 500.
    """
    details = [
        {key: value for key, value in detail.items() if key != "input"}
        for detail in error.errors()
    ]
    return JSONResponse(
        {"detail": jsonable_encoder(details)},
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
    )
