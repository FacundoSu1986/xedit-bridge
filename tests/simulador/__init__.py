"""Simulador de SSEEdit para las pruebas (no es el motor real).

Los scripts se ejecutan con el intérprete Pascal auténtico (JvInterpreter, la versión que
incluye SSEEdit 4.1.5f, compilada con Free Pascal). Las funciones de xEdit las responde un
modelo en Python (:mod:`tests.simulador.modelo`) escrito a partir del código fuente.

Encuentra errores de sintaxis, de tipos y de lógica en los scripts. No reemplaza una
prueba con SSEEdit y plugins reales.
"""
