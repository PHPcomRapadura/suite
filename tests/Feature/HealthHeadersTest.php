<?php

use Illuminate\Foundation\Events\DiagnosingHealth;
use Illuminate\Support\Facades\Event;

it('impede o armazenamento e a indexação da resposta de saúde', function (string $method, bool $json, bool $falha) {
    if ($falha) {
        config(['app.debug' => false]);
        Event::listen(DiagnosingHealth::class, function () {
            throw new RuntimeException('Falha no diagnóstico de saúde');
        });
    }

    $response = $json ? $this->json($method, '/up') : $this->call($method, '/up');
    $response->assertStatus($falha ? 500 : 200);

    if ($method === 'HEAD') {
        $response->assertContent('');
    } elseif ($json) {
        $response->assertExactJson(['status' => $falha ? 'down' : 'up']);
    }

    expect($response->headers->hasCacheControlDirective('private'))->toBeTrue();
    expect($response->headers->hasCacheControlDirective('no-cache'))->toBeTrue();
    expect($response->headers->hasCacheControlDirective('no-store'))->toBeTrue();
    $response->assertHeader('X-Robots-Tag', 'noindex');
})->with(['GET', 'HEAD'])->with([
    'HTML' => [false, false],
    'JSON' => [true, false],
    'JSON com falha no diagnóstico' => [true, true],
]);

it('preserva os cabeçalhos fora da verificação de saúde', function (string $method, string $uri, int $status) {
    $response = $this->call($method, $uri)->assertStatus($status);

    expect($response->headers->hasCacheControlDirective('private'))->toBeTrue();
    expect($response->headers->hasCacheControlDirective('no-cache'))->toBeTrue();
    expect($response->headers->hasCacheControlDirective('no-store'))->toBeFalse();
    $response->assertHeaderMissing('X-Robots-Tag');
})->with([
    ['GET', '/robots.txt', 200],
    ['GET', '/up/missing', 404],
    ['POST', '/up', 405],
    ['OPTIONS', '/up', 200],
]);

it('impede o armazenamento da resposta de saúde com parâmetros na URL', function (string $method, bool $json) {
    $uri = '/up?probe=1';
    $response = $json ? $this->json($method, $uri) : $this->call($method, $uri);
    $response->assertOk();

    expect($response->headers->hasCacheControlDirective('private'))->toBeTrue();
    expect($response->headers->hasCacheControlDirective('no-cache'))->toBeTrue();
    expect($response->headers->hasCacheControlDirective('no-store'))->toBeTrue();
})->with(['GET', 'HEAD'])->with([
    'HTML' => [false],
    'JSON' => [true],
]);
