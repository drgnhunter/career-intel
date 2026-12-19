from django.shortcuts import render

# Create your views here.

from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status

from .services.foundry_client import send_message


class AgentChatView(APIView):

    def post(self, request):
        message = request.data.get("message")

        if not isinstance(message, str) or not message.strip():
            return Response(
                {"error": "A message is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            result = send_message(message.strip())

            return Response({
                "success": True,
                "conversation_id": result["conversation_id"],
                "reply": result["response"],
            })

        except Exception:
            # Log the exception on the server; don't expose credentials
            # or internal error details to API clients.
            import logging
            logging.exception("Foundry agent request failed.")

            return Response(
                {"success": False, "error": "Agent request failed."},
                status=status.HTTP_502_BAD_GATEWAY,
            )
