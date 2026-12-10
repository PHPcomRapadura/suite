<?php

namespace Tests\Feature;

use App\Http\Middleware\PreloadLinkHeaders;
use Illuminate\Foundation\Testing\RefreshDatabase;
use Illuminate\Http\JsonResponse;
use Illuminate\Http\Request;
use Illuminate\Http\Response;
use Illuminate\Support\Facades\Vite;
use Tests\TestCase;

class PreloadLinkHeadersTest extends TestCase
{
    use RefreshDatabase;

    public function test_the_home_page_names_its_stylesheet_and_script_in_the_link_header(): void
    {
        $response = $this->get('/');

        $response->assertStatus(200);
        $link = (string) $response->headers->get('Link');

        $this->assertMatchesRegularExpression('#<[^>]+/build/assets/app-[A-Za-z0-9_-]+\.css>; rel="preload"; as="style"#', $link);
        $this->assertMatchesRegularExpression('#<[^>]+/build/assets/app-[A-Za-z0-9_-]+\.js>; rel="modulepreload"; as="script"#', $link);

        // Every hinted file is one the page itself asks for.
        preg_match_all('#<([^>]+)>#', $link, $matches);
        $this->assertNotEmpty($matches[1]);
        $this->assertLessThanOrEqual(PreloadLinkHeaders::LIMIT, count($matches[1]));
        foreach ($matches[1] as $url) {
            $response->assertSee('href="'.$url.'"', false);
        }
    }

    public function test_the_fonts_stay_in_the_page_and_out_of_the_header(): void
    {
        $response = $this->get('/');

        // The page still preloads them; a header would make every unicode-range file a download.
        $response->assertSee('as="font"', false);
        $this->assertStringNotContainsString('font', (string) $response->headers->get('Link'));
        $this->assertStringNotContainsString('.woff2', (string) $response->headers->get('Link'));
    }

    public function test_an_answer_that_is_not_a_page_has_no_link_header(): void
    {
        $this->get('/esta-pagina-nao-existe-de-jeito-nenhum')->assertStatus(404)->assertHeaderMissing('Link');
        $this->get('/sitemap.xml')->assertStatus(200)->assertHeaderMissing('Link');
        $this->post('/')->assertHeaderMissing('Link');
    }

    public function test_only_plain_style_and_script_preloads_are_kept_and_at_most_the_limit(): void
    {
        $assets = [
            'https://suite.test/build/assets/lexend-400-normal-a.woff2' => ['rel="preload"', 'as="font"', 'type="font/woff2"', 'crossorigin="anonymous"'],
            'https://suite.test/build/assets/app-a.css' => ['rel="preload"', 'as="style"', 'nonce="secret-nonce"', 'integrity="sha384-x"'],
            'https://suite.test/build/assets/a.css>; rel="preload", <https://evil.example/x' => ['rel="preload"', 'as="style"'],
            "https://suite.test/build/assets/b.css\r\nSet-Cookie: x=1" => ['rel="preload"', 'as="style"'],
            'https://suite.test/build/assets/hero.avif' => ['rel="preload"', 'as="image"'],
            '/build/assets/app-b.js' => ['rel="modulepreload"', 'as="script"'],
        ];
        foreach (range(1, 10) as $n) {
            $assets["https://suite.test/build/assets/chunk-{$n}.js"] = ['rel="modulepreload"', 'as="script"'];
        }
        Vite::shouldReceive('preloadedAssets')->andReturn($assets);

        $page = fn () => (new PreloadLinkHeaders)->handle(Request::create('/'), fn () => new Response('<html></html>'));
        $link = (string) $page()->headers->get('Link');

        $this->assertStringStartsWith(
            '<https://suite.test/build/assets/app-a.css>; rel="preload"; as="style", </build/assets/app-b.js>; rel="modulepreload"; as="script", <https://suite.test/build/assets/chunk-1.js>; rel="modulepreload"; as="script"',
            $link,
        );
        $this->assertSame(PreloadLinkHeaders::LIMIT, substr_count($link, '; rel='));
        foreach (['woff2', 'nonce', 'integrity', 'evil.example', 'Set-Cookie', 'avif'] as $absent) {
            $this->assertStringNotContainsString($absent, $link);
        }

        $middleware = new PreloadLinkHeaders;
        $this->assertFalse($middleware->handle(Request::create('/'), fn () => new JsonResponse(['ok' => true]))->headers->has('Link'));
        $this->assertFalse($middleware->handle(Request::create('/'), fn () => new Response('missing', 404))->headers->has('Link'));
        $this->assertFalse($middleware->handle(Request::create('/', 'POST'), fn () => new Response('<html></html>'))->headers->has('Link'));
    }

    public function test_a_page_without_preloads_has_no_link_header(): void
    {
        Vite::shouldReceive('preloadedAssets')->andReturn([]);

        $response = (new PreloadLinkHeaders)->handle(Request::create('/'), fn () => new Response('<html></html>'));

        $this->assertFalse($response->headers->has('Link'));
    }
}
