<?php

namespace App\Http\Middleware;

use Closure;
use Illuminate\Http\Request;
use Illuminate\Http\Response as PageResponse;
use Illuminate\Support\Facades\Vite;
use Symfony\Component\HttpFoundation\Response;

/**
 * Repete no header `Link` os preloads de CSS e JS que o `@vite` já escreve no <head>.
 *
 * O navegador só descobre esses arquivos quando o HTML chega, e a página leva cerca de
 * meio segundo para ser gerada. O Cloudflare guarda os headers `Link` da última resposta
 * de cada URL e os envia como "103 Early Hints" enquanto espera a próxima (configuração
 * Early Hints da zona): os arquivos começam a baixar antes de o PHP responder.
 *
 * Não usamos `AddLinkHeadersForPreloadedAssets` do framework porque ele lista primeiro as
 * fontes do `@fonts`: uma por faixa de `unicode-range`, das quais o navegador escolhe as
 * que o texto pede. Num header elas seriam doze downloads disputando banda com o CSS.
 */
class PreloadLinkHeaders
{
    /** Um hint é uma requisição que o navegador abre: poucos, e só os que bloqueiam a página. */
    public const LIMIT = 6;

    public function handle(Request $request, Closure $next): Response
    {
        $response = $next($request);

        // Só páginas: JSON, redirects, downloads e erros não têm o que antecipar.
        if (! $response instanceof PageResponse || ! $request->isMethod('GET') || $response->getStatusCode() !== 200) {
            return $response;
        }

        $links = [];

        foreach (Vite::preloadedAssets() as $url => $attributes) {
            // Só os atributos que dizem o que o arquivo é; nonce e integrity ficam na tag.
            $kept = array_values(array_filter(
                $attributes,
                fn ($attribute) => is_string($attribute) && preg_match('/\A(rel="(preload|modulepreload)"|as="(style|script)")\z/', $attribute) === 1,
            ));

            // A URL vai dentro de <...> num header: só caracteres que não precisam de escape.
            if (count($kept) !== 2 || ! is_string($url) || preg_match('#\A(https?://[A-Za-z0-9.-]+(:[0-9]+)?)?/[A-Za-z0-9._~/-]+\z#', $url) !== 1) {
                continue;
            }

            $links[] = "<{$url}>; ".implode('; ', $kept);

            if (count($links) === self::LIMIT) {
                break;
            }
        }

        if ($links !== []) {
            $response->headers->set('Link', implode(', ', $links), false);
        }

        return $response;
    }
}
